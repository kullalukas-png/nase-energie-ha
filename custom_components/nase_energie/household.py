"""Opt-in snapshots. Never send local ids, raw attributes, or queued old states."""
import re

MAX_SENSORS = 32


def selection(values):
    if (not isinstance(values, list) or len(values) > MAX_SENSORS
            or any(not isinstance(key, str) or not re.fullmatch(r"(?:binary_)?sensor\.[a-z0-9_]+", key)
                   for key in values) or len(set(values)) != len(values)):
        raise ValueError("invalid_household")
    return values


def clean(value, size):
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value or ""))
    return " ".join(text.split())[:size]


def snapshot(states, selected, now):
    items = []
    for index, key in enumerate(selection(selected), 1):
        state = states.get(key)
        attrs = state.attributes if state else {}
        binary = key.startswith("binary_sensor.")
        name = clean(attrs.get("friendly_name"), 72)
        value = state.state if state else None
        if not isinstance(value, str) or value in ("unknown", "unavailable") or len(value) > 96:
            value = None
        if binary and value not in ("on", "off"):
            value = None
        items.append({
            "name": name if name and name != key else f"Senzor {index}",
            "kind": "binary" if binary else "sensor",
            "value": clean(value, 96) or None,
            "unit": "" if binary else clean(attrs.get("unit_of_measurement"), 20),
            "class": clean(attrs.get("device_class"), 32),
        })
    return {"sample_ms": now, "items": items}
