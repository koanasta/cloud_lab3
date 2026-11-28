import os
from datetime import timedelta
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

from common import authorized, client, iso, now, parse_time, response, sql
from validation import SENSOR_ID

SELECT = """
SELECT sensor_id, sensor_type, value, unit, raw_value, raw_unit, lat, lon,
       to_char(measured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS measured_at,
       delta, is_anomaly, anomaly_reason, object_key
FROM measurements
WHERE sensor_id = :sensor_id
  AND measured_at >= CAST(:time_from AS timestamptz)
  AND measured_at <= CAST(:time_to AS timestamptz)
ORDER BY measured_at DESC
LIMIT :row_limit
"""

URL_TTL_SECONDS = 600


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def from_postgres(sensor_id, time_from, time_to, limit):
    rows = sql(SELECT, {
        "sensor_id": sensor_id,
        "time_from": time_from,
        "time_to": time_to,
        "row_limit": limit,
    })
    return [{
        "sensor_id": row["sensor_id"],
        "sensor_type": row["sensor_type"],
        "value": row["value"],
        "unit": row["unit"],
        "raw": {"value": row["raw_value"], "unit": row["raw_unit"]},
        "location": {"lat": row["lat"], "lon": row["lon"]},
        "measured_at": row["measured_at"],
        "delta": row["delta"],
        "is_anomaly": row["is_anomaly"],
        "anomaly_reason": row["anomaly_reason"],
        "object_key": row["object_key"],
    } for row in rows]


def from_dynamodb(sensor_id, time_from, time_to, limit):
    table = boto3.resource("dynamodb").Table(os.environ["RAW_TABLE"])
    result = table.query(
        KeyConditionExpression=Key("sensor_id").eq(sensor_id) & Key("measured_at").between(time_from, time_to),
        ScanIndexForward=False,
        Limit=limit,
    )
    return [_plain(item) for item in result["Items"]]


def add_image_urls(items):
    for item in items:
        if item.get("object_key"):
            item["image_url"] = client("s3").generate_presigned_url(
                "get_object",
                Params={"Bucket": os.environ["IMAGES_BUCKET"], "Key": item["object_key"]},
                ExpiresIn=URL_TTL_SECONDS,
            )
    return items


def handler(event, context):
    if not authorized(event):
        return response(401, {"error": "missing or invalid x-api-key"})

    sensor_id = (event.get("pathParameters") or {}).get("sensor_id", "")
    query = event.get("queryStringParameters") or {}
    errors = []

    if not SENSOR_ID.match(sensor_id):
        errors.append("sensor_id: letters, digits, '-' or '_'")

    try:
        time_to = parse_time(query["to"]) if "to" in query else now()
    except ValueError as error:
        errors.append(f"to: {error}")
        time_to = now()
    try:
        time_from = parse_time(query["from"]) if "from" in query else time_to - timedelta(hours=1)
    except ValueError as error:
        errors.append(f"from: {error}")
        time_from = time_to

    if time_from > time_to:
        errors.append("from must not be later than to")

    try:
        limit = int(query.get("limit", "100"))
        if not 1 <= limit <= 1000:
            raise ValueError
    except ValueError:
        errors.append("limit: integer from 1 to 1000")
        limit = 100

    source = query.get("source", "postgres")
    if source not in ("postgres", "dynamodb"):
        errors.append("source: postgres or dynamodb")

    if errors:
        return response(400, {"error": "invalid request", "details": errors})

    reader = from_dynamodb if source == "dynamodb" else from_postgres
    items = reader(sensor_id, iso(time_from), iso(time_to), limit)
    return response(200, add_image_urls(items))
