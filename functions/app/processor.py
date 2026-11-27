import json
import os
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

from common import client, iso, now, parse_time, sql, sql_batch
from rules import RejectedMessage, process

INSERT = """
INSERT INTO measurements
    (message_id, sensor_id, sensor_type, value, unit, raw_value, raw_unit,
     lat, lon, measured_at, delta, is_anomaly, anomaly_reason, object_key)
VALUES
    (:message_id, :sensor_id, :sensor_type, :value, :unit, :raw_value, :raw_unit,
     :lat, :lon, CAST(:measured_at AS timestamptz), :delta, :is_anomaly, :anomaly_reason, :object_key)
ON CONFLICT (sensor_id, measured_at) DO NOTHING
"""

_raw_table = None


def log(**fields):
    print(json.dumps(fields, ensure_ascii=False))


def raw_table():
    global _raw_table
    if _raw_table is None and os.environ.get("RAW_TABLE"):
        _raw_table = boto3.resource("dynamodb").Table(os.environ["RAW_TABLE"])
    return _raw_table


def image_size(object_key):
    try:
        head = client("s3").head_object(Bucket=os.environ["IMAGES_BUCKET"], Key=object_key)
    except ClientError as error:
        if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            raise ValueError(f"image {object_key} is not uploaded yet") from error
        raise
    return head["ContentLength"]


def store_raw(items):
    table = raw_table()
    if table is None:
        return
    received_at = iso(now())
    with table.batch_writer(overwrite_by_pkeys=["sensor_id", "measured_at"]) as batch:
        for record, message, measured_at in items:
            item = json.loads(json.dumps(message), parse_float=Decimal, parse_int=Decimal)
            item["measured_at"] = measured_at
            item["message_id"] = record["messageId"]
            item["received_at"] = received_at
            batch.put_item(Item=item)


def latest_values(earliest):
    if not earliest:
        return {}
    clauses, params = [], {}
    for index, (sensor_id, moment) in enumerate(earliest.items()):
        clauses.append(f"(sensor_id = :s{index} AND measured_at < CAST(:t{index} AS timestamptz))")
        params[f"s{index}"] = sensor_id
        params[f"t{index}"] = moment
    rows = sql(
        "SELECT DISTINCT ON (sensor_id) sensor_id, value FROM measurements WHERE "
        + " OR ".join(clauses)
        + " ORDER BY sensor_id, measured_at DESC",
        params,
    )
    return {row["sensor_id"]: row["value"] for row in rows}


def insert_rows(rows):
    sql_batch(INSERT, rows)


def fail(record, error, failures):
    log(
        level="error",
        event="failed",
        message_id=record["messageId"],
        receive_count=int(record.get("attributes", {}).get("ApproximateReceiveCount", 1)),
        error=str(error),
    )
    failures.append({"itemIdentifier": record["messageId"]})


def handler(event, context):
    records = event.get("Records", [])
    failures = []
    parsed = []
    seen = set()

    for record in records:
        try:
            message = json.loads(record["body"])
            measured_at = iso(parse_time(message["measured_at"]))
            if message.get("sensor_type") == "camera":
                message = dict(message, value=image_size(message["object_key"]), unit="bytes")
        except Exception as error:
            fail(record, error, failures)
            continue
        key = (message["sensor_id"], measured_at)
        if key in seen:
            log(event="duplicate_in_batch", message_id=record["messageId"], sensor_id=key[0], measured_at=key[1])
            continue
        seen.add(key)
        parsed.append((record, message, measured_at))

    parsed.sort(key=lambda item: (item[1]["sensor_id"], item[2]))
    earliest = {}
    for _, message, measured_at in parsed:
        earliest.setdefault(message["sensor_id"], measured_at)

    try:
        store_raw(parsed)
        previous = latest_values(earliest)
    except Exception as error:
        for record, _, _ in parsed:
            fail(record, error, failures)
        return {"batchItemFailures": failures}

    rows, stored_records, anomalies = [], [], 0
    for record, message, measured_at in parsed:
        try:
            result = process(message, previous.get(message["sensor_id"]))
        except RejectedMessage as error:
            fail(record, error, failures)
            continue
        previous[message["sensor_id"]] = result["value"]
        anomalies += result["is_anomaly"]
        rows.append({
            "message_id": record["messageId"],
            "sensor_id": message["sensor_id"],
            "sensor_type": message["sensor_type"],
            "value": result["value"],
            "unit": result["unit"],
            "raw_value": result["raw_value"],
            "raw_unit": result["raw_unit"],
            "lat": float(message["location"]["lat"]),
            "lon": float(message["location"]["lon"]),
            "measured_at": measured_at,
            "delta": result["delta"],
            "is_anomaly": result["is_anomaly"],
            "anomaly_reason": result["anomaly_reason"],
            "object_key": message.get("object_key"),
        })
        stored_records.append(record)
        log(
            event="processed",
            sensor_id=message["sensor_id"],
            sensor_type=message["sensor_type"],
            value=result["value"],
            unit=result["unit"],
            delta=result["delta"],
            anomaly=result["anomaly_reason"],
            measured_at=measured_at,
        )

    try:
        insert_rows(rows)
    except Exception as error:
        for record in stored_records:
            fail(record, error, failures)
        stored_records = []

    log(
        event="batch",
        received=len(records),
        stored=len(stored_records),
        failed=len(failures),
        anomalies=anomalies,
    )
    return {"batchItemFailures": failures}
