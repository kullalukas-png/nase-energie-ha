"""Optional, live-only phase voltages for portal entries with this capability."""
from math import isfinite

from .const import DEFAULT_URL

PHASE_KEYS = ("grid_voltage_l1", "grid_voltage_l2", "grid_voltage_l3")
VOLTS_PER_UNIT = {"mV": 0.001, "V": 1.0, "kV": 1000.0}


def supports_grid_voltage(entry_data):
    # The portal currently exposes this pilot endpoint for one paired installation.
    return entry_data.get("portal_url") == DEFAULT_URL and entry_data.get("installation_id") == 5


def voltage_selection(user_input, samples):
    selected = {}
    for key in PHASE_KEYS:
        entity_id = user_input.get(key)
        if not entity_id:
            continue
        if entity_id in selected.values():
            raise ValueError("duplicate_sensor")
        if entity_id not in samples:
            raise ValueError("missing_sensor")
        if samples[entity_id]["unit"] not in VOLTS_PER_UNIT:
            raise ValueError("invalid_voltage_unit")
        selected[key] = entity_id
    return selected


def phase_sample(state, measured_at):
    if state is None or state.attributes.get("restored"):
        return None
    scale = VOLTS_PER_UNIT.get(state.attributes.get("unit_of_measurement"))
    reported = getattr(state, "last_reported", None) or state.last_updated
    if scale is None or reported is None:
        return None
    at = int(reported.timestamp())
    if not measured_at - 300 <= at <= measured_at + 30:
        return None
    try:
        volts = float(state.state) * scale
    except (ValueError, TypeError):
        return None
    if not isfinite(volts) or not 0 <= volts <= 500:
        return None
    return {"v": volts, "at": at}


def voltage_payload(states, selected, measured_at):
    phases = [phase_sample(states.get(selected[key]), measured_at) if key in selected else None
              for key in PHASE_KEYS]
    return {"measured_at": measured_at, "phases": phases}
