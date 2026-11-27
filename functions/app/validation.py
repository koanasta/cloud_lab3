import math
import re
from datetime import timedelta

from common import SENSOR_TYPES, now, parse_time

SENSOR_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
REQUIRED = ("sensor_id", "sensor_type", "value", "unit", "location", "measured_at")


class ValidationError(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate(payload):
    if not isinstance(payload, dict):
        raise ValidationError(["body must be a JSON object"])

    errors = [f"{field}: required" for field in REQUIRED if field not in payload]

    sensor_id = payload.get("sensor_id")
    if "sensor_id" in payload and not (isinstance(sensor_id, str) and SENSOR_ID.match(sensor_id)):
        errors.append("sensor_id: string of 1-64 letters, digits, '-' or '_'")

    sensor_type = payload.get("sensor_type")
    if "sensor_type" in payload and sensor_type not in SENSOR_TYPES:
        errors.append(f"sensor_type: one of {', '.join(SENSOR_TYPES)}")

    if "value" in payload and not _number(payload["value"]):
        errors.append("value: number")

    unit = payload.get("unit")
    if "unit" in payload and not (isinstance(unit, str) and 0 < len(unit) <= 16):
        errors.append("unit: string of 1-16 characters")

    location = payload.get("location")
    if "location" in payload:
        if not isinstance(location, dict):
            errors.append("location: object with lat and lon")
        else:
            lat, lon = location.get("lat"), location.get("lon")
            if not (_number(lat) and -90 <= lat <= 90):
                errors.append("location.lat: number from -90 to 90")
            if not (_number(lon) and -180 <= lon <= 180):
                errors.append("location.lon: number from -180 to 180")

    if "measured_at" in payload:
        try:
            measured_at = parse_time(payload["measured_at"])
            if measured_at > now() + timedelta(minutes=5):
                errors.append("measured_at: more than 5 minutes in the future")
        except ValueError as error:
            errors.append(f"measured_at: {error}")

    if sensor_type == "camera":
        object_key = payload.get("object_key")
        if not (isinstance(object_key, str) and object_key.startswith("cameras/")):
            errors.append("object_key: required for camera, must start with cameras/")

    if errors:
        raise ValidationError(errors)
    return payload
