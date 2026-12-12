"""Two hours of bounded in-memory retry history; never fabricate a sample."""
import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone

from .api import PortalClient, PortalError
from .const import QUEUE_LIMIT
from .grid_voltage import supports_grid_voltage, voltage_payload
from .household import snapshot
from .telemetry import payload


class Sender:
    def __init__(self, hass, session, settings, auth_failed=None):
        self.hass = hass
        self.settings = settings
        self.client = PortalClient(session, settings["portal_url"])
        self.queue = deque(maxlen=QUEUE_LIMIT)
        self.status = "waiting"
        self.last_success = None
        self.dropped = 0
        self.failures = 0
        self.retry_at = datetime.min.replace(tzinfo=timezone.utc)
        self.voltage_retry_at = self.retry_at
        self.home_retry_at = self.retry_at
        self.home_cleared = False
        self.listeners = set()
        self.unsubscribe = None
        self.task = None
        self.auth_failed = auth_failed

    def schedule(self, _now=None):
        if self.task is None or self.task.done():
            self.task = self.hass.async_create_task(self.tick())

    async def tick(self):
        await self._send_energy()
        await self._send_household()
        await self._send_voltage()

    async def _send_household(self):
        selected = self.settings.get("household")
        now = datetime.now(timezone.utc)
        if (selected is None or self.home_cleared or not self.settings.get("enabled", True)
                or self.status == "invalid_auth" or now < self.home_retry_at):
            return
        try:
            sample = snapshot(self.hass.states, selected, int(now.timestamp() * 1000))
            result = await self.client.request("home_snapshot", sample, self.settings["token"])
            if result.get("accepted") is not True:
                raise PortalError("invalid_response")
            self.home_cleared = not selected
        except (ValueError, PortalError) as error:
            # One fresh snapshot per attempt. No retries of earlier selections.
            delay = 900 if getattr(error, "code", "") in ("rate_limited", "invalid_auth") else 60
            self.home_retry_at = now + timedelta(seconds=delay)

    async def _send_voltage(self):
        selected = self.settings.get("grid_voltage")
        if (not selected or not supports_grid_voltage(self.settings)
                or not self.settings.get("enabled", True) or self.status == "invalid_auth"):
            return
        now = datetime.now(timezone.utc)
        if now < self.voltage_retry_at:
            return
        sample = voltage_payload(self.hass.states, selected, int(now.timestamp()))
        try:
            result = await self.client.request("grid_voltage", sample, self.settings["token"])
            if result.get("accepted") is not True:
                raise PortalError("invalid_response")
        except PortalError as error:
            # This optional live reading has no backlog and its failures must not
            # pause the existing energy uploader or trigger credential replacement.
            delay = 900 if error.code in ("rate_limited", "invalid_auth") else 60
            self.voltage_retry_at = now + timedelta(seconds=delay)

    async def _send_energy(self):
        now = datetime.now(timezone.utc)
        try:
            if not self.settings.get("enabled", True):
                self.status = "paused"
                return
            if self.status == "invalid_auth":
                return
            samples = {}
            for entities in self.settings["mapping"].values():
                for entity in entities:
                    state = self.hass.states.get(entity)
                    if state:
                        samples[entity] = {"value": state.state, "unit": state.attributes.get("unit_of_measurement")}
            for channel in self.settings.get("pv_strings", []):
                state = self.hass.states.get(channel["entity_id"])
                if state:
                    samples[channel["entity_id"]] = {"value": state.state, "unit": state.attributes.get("unit_of_measurement")}
            sample = payload(now.isoformat(timespec="seconds"), self.settings["mapping"], self.settings["signs"], samples,
                             self.settings.get("pv_strings"))
            if sample is not None:
                if len(self.queue) == QUEUE_LIMIT:
                    self.dropped += 1
                self.queue.append(sample)
            if now < self.retry_at:
                return
            if not self.queue:
                self.status = "no_data"
                return
            # Max 3 requests/minute (180/hour), below portal's 360/hour limit.
            for _ in range(min(3, len(self.queue))):
                await self.client.send(self.settings["token"], self.queue[0])
                self.queue.popleft()
                self.last_success = datetime.now(timezone.utc)
            self.status = "online" if sample is not None else "no_data"
            self.failures = 0
        except PortalError as error:
            self.status = error.code if error.code in ("invalid_auth", "pv_strings_not_ready") else "offline"
            self.failures = min(self.failures + 1, 8)
            delay = 15 * 60 if error.code in ("rate_limited", "pv_strings_not_ready") else min(60 * 2 ** (self.failures - 1), 15 * 60)
            self.retry_at = now + timedelta(seconds=delay)
            if error.code == "invalid_auth" and self.auth_failed is not None:
                # Stop sending and ask HA to repair this same entry exactly once.
                self.auth_failed()
        finally:
            for listener in tuple(self.listeners):
                listener()

    async def close(self):
        if self.unsubscribe:
            self.unsubscribe()
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        self.listeners.clear()
        self.queue.clear()

