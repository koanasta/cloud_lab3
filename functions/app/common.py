import hmac
import json
import os
import time
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

SENSOR_TYPES = ("temperature", "humidity", "light", "camera")

_clients = {}


def client(name):
    if name not in _clients:
        _clients[name] = boto3.client(name)
    return _clients[name]


def response(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def authorized(event):
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    supplied = headers.get("x-api-key", "")
    return hmac.compare_digest(supplied.encode(), os.environ["API_KEY"].encode())


def parse_time(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("must be an ISO 8601 string")
    text = value.strip()
    if not (text.endswith("Z") or text.endswith("+00:00")):
        raise ValueError("must be in UTC and end with Z")
    moment = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    return moment.astimezone(timezone.utc)


def iso(moment):
    moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def now():
    return datetime.now(timezone.utc)


def _param(name, value):
    if value is None:
        return {"name": name, "value": {"isNull": True}}
    if isinstance(value, bool):
        return {"name": name, "value": {"booleanValue": value}}
    if isinstance(value, int):
        return {"name": name, "value": {"longValue": value}}
    if isinstance(value, float):
        return {"name": name, "value": {"doubleValue": value}}
    return {"name": name, "value": {"stringValue": str(value)}}


def _database():
    return {
        "resourceArn": os.environ["DB_CLUSTER_ARN"],
        "secretArn": os.environ["DB_SECRET_ARN"],
        "database": os.environ["DB_NAME"],
    }


def _with_resume_retry(call):
    delay = 1.0
    for attempt in range(10):
        try:
            return call()
        except ClientError as error:
            code = error.response["Error"]["Code"]
            if code != "DatabaseResumingException" or attempt == 9:
                raise
            print(json.dumps({"level": "info", "event": "database_resuming", "retry_in_s": delay}))
            time.sleep(delay)
            delay = min(delay * 2, 8.0)


def sql(statement, params=None):
    args = dict(_database(), sql=statement, formatRecordsAs="JSON")
    args["parameters"] = [_param(key, value) for key, value in (params or {}).items()]
    result = _with_resume_retry(lambda: client("rds-data").execute_statement(**args))
    if "formattedRecords" in result:
        return json.loads(result["formattedRecords"])
    return result.get("numberOfRecordsUpdated", 0)


def sql_batch(statement, rows):
    if not rows:
        return
    args = dict(_database(), sql=statement)
    args["parameterSets"] = [[_param(key, value) for key, value in row.items()] for row in rows]
    _with_resume_retry(lambda: client("rds-data").batch_execute_statement(**args))
