import hmac
import json
import os
import ssl
from datetime import datetime, timezone

import boto3
from botocore.config import Config

SENSOR_TYPES = ("temperature", "humidity", "light", "camera")

_clients = {}


def client(name):
    if name not in _clients:
        if name == "s3":
            region = os.environ.get("AWS_REGION", "eu-central-1")
            _clients[name] = boto3.client(
                "s3",
                region_name=region,
                endpoint_url=f"https://s3.{region}.amazonaws.com",
                config=Config(s3={"addressing_style": "virtual"}),
            )
        else:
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


RDS_CA = os.path.join(os.path.dirname(__file__), "rds-ca.pem")

_connection = None


def _connect():
    import pg8000.native

    host = os.environ["DB_HOST"]
    port = int(os.environ.get("DB_PORT", "5432"))
    return pg8000.native.Connection(
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=host,
        port=port,
        database=os.environ["DB_NAME"],
        ssl_context=ssl.create_default_context(cafile=RDS_CA),
        timeout=15,
    )


def _drop_connection():
    global _connection
    if _connection is not None:
        try:
            _connection.close()
        except Exception:
            pass
    _connection = None


def _with_connection(work):
    global _connection
    import pg8000.exceptions

    for attempt in range(2):
        if _connection is None:
            _connection = _connect()
        try:
            return work(_connection)
        except (pg8000.exceptions.InterfaceError, OSError) as error:
            _drop_connection()
            if attempt == 1:
                raise
            print(json.dumps({"level": "info", "event": "reconnect", "error": str(error)}))


def _rows(connection, result):
    if connection.columns is None:
        return connection.row_count
    names = [column["name"] for column in connection.columns]
    return [dict(zip(names, row)) for row in result or []]


def sql(statement, params=None):
    return _with_connection(lambda connection: _rows(connection, connection.run(statement, **(params or {}))))


def sql_batch(statement, rows):
    if not rows:
        return

    def work(connection):
        connection.run("BEGIN")
        try:
            for row in rows:
                connection.run(statement, **row)
            connection.run("COMMIT")
        except Exception:
            try:
                connection.run("ROLLBACK")
            except Exception:
                _drop_connection()
            raise

    _with_connection(work)
