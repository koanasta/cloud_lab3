MAX_IMAGE_BYTES = 1024 * 1024

RULES = {
    "temperature": {"unit": "C", "possible": (-273.15, 1000.0), "normal": (-30.0, 50.0), "max_step": 5.0},
    "humidity": {"unit": "%", "possible": (0.0, 100.0), "normal": (20.0, 90.0), "max_step": 10.0},
    "light": {"unit": "lx", "possible": (0.0, 200000.0), "normal": (0.0, 100000.0), "max_step": 20000.0},
    "camera": {"unit": "bytes", "possible": (1.0, 50 * MAX_IMAGE_BYTES), "normal": (1.0, MAX_IMAGE_BYTES), "max_step": None},
}

CONVERSIONS = {
    "temperature": {
        "C": lambda v: v,
        "°C": lambda v: v,
        "F": lambda v: (v - 32.0) * 5.0 / 9.0,
        "°F": lambda v: (v - 32.0) * 5.0 / 9.0,
        "K": lambda v: v - 273.15,
    },
    "humidity": {
        "%": lambda v: v,
        "fraction": lambda v: v * 100.0,
    },
    "light": {
        "lx": lambda v: v,
        "lux": lambda v: v,
        "klx": lambda v: v * 1000.0,
        "fc": lambda v: v * 10.7639,
    },
    "camera": {
        "bytes": lambda v: v,
        "B": lambda v: v,
        "KB": lambda v: v * 1024.0,
    },
}


class RejectedMessage(Exception):
    pass


def process(message, previous_value):
    sensor_type = message["sensor_type"]
    rule = RULES[sensor_type]
    raw_value = float(message["value"])
    raw_unit = message["unit"]

    convert = CONVERSIONS[sensor_type].get(raw_unit)
    if convert is None:
        raise RejectedMessage(f"unknown unit '{raw_unit}' for {sensor_type}")
    value = round(convert(raw_value), 3)

    low, high = rule["possible"]
    if not low <= value <= high:
        raise RejectedMessage(f"{sensor_type} value {value} {rule['unit']} is physically impossible")

    reasons = []
    normal_low, normal_high = rule["normal"]
    if not normal_low <= value <= normal_high:
        reasons.append(f"outside normal range {normal_low}..{normal_high} {rule['unit']}")

    delta = None
    if rule["max_step"] is not None and previous_value is not None:
        delta = round(value - previous_value, 3)
        if abs(delta) > rule["max_step"]:
            reasons.append(f"jump of {delta} {rule['unit']} from previous measurement")

    return {
        "value": value,
        "unit": rule["unit"],
        "raw_value": raw_value,
        "raw_unit": raw_unit,
        "delta": delta,
        "is_anomaly": bool(reasons),
        "anomaly_reason": "; ".join(reasons) or None,
    }
