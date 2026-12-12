"""Privacy and opt-in contracts for the household channel."""
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock

package = ModuleType("household_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/nase_energie")]
sys.modules["household_test"] = package
h = importlib.import_module("household_test.household")
sender = importlib.import_module("household_test.sender")


class Household(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.states = {
            "sensor.living": SimpleNamespace(state="0", attributes={
                "friendly_name": "Obývák", "private": "do not upload", "unit_of_measurement": "°C"}),
            "binary_sensor.door": SimpleNamespace(state="off", attributes={"device_class": "door"}),
            "sensor.problem": SimpleNamespace(state="unavailable", attributes={}),
            "sensor.excluded": SimpleNamespace(state="secret", attributes={}),
        }

    def test_allowed_selection(self):
        for bad in [["light.kitchen"], ["switch.outlet"], ["sensor.a"]*2, ["sensor.bad*x"],
                    ["sensor.x"+str(i) for i in range(33)], "sensor.x", [1]]:
            with self.assertRaises(ValueError):
                h.selection(bad)

    def test_no_ids_no_attributes(self):
        result = h.snapshot(self.states, ["sensor.living", "binary_sensor.door", "sensor.problem", "sensor.gone"], 10)
        self.assertEqual([x["value"] for x in result["items"]], ["0", "off", None, None])
        self.assertEqual(result["items"][0]["name"], "Obývák")
        for text in ["sensor.", "secret", "private", "do not upload"]:
            self.assertNotIn(text, str(result))

    async def test_no_implicit_consent(self):
        settings = {"portal_url": "https://portal.test", "token": "test"}
        job = sender.Sender(SimpleNamespace(states=self.states), None, settings)
        job.client.request = AsyncMock(return_value={"accepted": True})
        job._send_energy = AsyncMock()
        await job.tick()
        settings.update(household=["sensor.living"], enabled=False)
        await job.tick()
        job.client.request.assert_not_awaited()
        settings["enabled"] = True
        await job.tick()
        self.assertEqual(job.client.request.await_args.args[1]["items"][0]["value"], "0")
        settings["household"] = []
        await job.tick()
        self.assertEqual(job.client.request.await_args.args[1]["items"], [])
        await job.tick()
        self.assertEqual(job.client.request.await_count, 2)
        self.assertEqual(job._send_energy.await_count, 5)
        self.assertFalse(job.queue)

    async def test_failure_is_isolated(self):
        settings = {"portal_url": "https://portal.test", "token": "test", "household": ["sensor.living"]}
        job = sender.Sender(SimpleNamespace(states=self.states), None, settings)
        job.client.request = AsyncMock(side_effect=sender.PortalError("invalid_auth"))
        job._send_energy = AsyncMock()
        job._send_voltage = AsyncMock()
        await job.tick()
        await job.tick()
        self.assertEqual(job.client.request.await_count, 1)
        self.assertEqual(job._send_energy.await_count, 2)
        self.assertEqual(job._send_voltage.await_count, 2)
        self.assertNotEqual(job.status, "invalid_auth")
