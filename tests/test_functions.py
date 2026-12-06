import base64
import json

import pytest

import history
import ingest
import processor
import upload
from rules import RejectedMessage, process
from validation import ValidationError, validate


def message(**overrides):
    base = {
        "sensor_id": "temp-01",
        "sensor_type": "temperature",
        "value": 69.8,
        "unit": "F",
        "location": {"lat": 49.84, "lon": 24.03},
        "measured_at": "2026-11-27T18:00:00.000Z",
    }
    base.update(overrides)
    return base


def record(body, message_id="m-1", receive_count="1"):
    return {"messageId": message_id, "body": json.dumps(body), "attributes": {"ApproximateReceiveCount": receive_count}}


def test_valid_message_passes():
    assert validate(message())["sensor_id"] == "temp-01"


def test_all_errors_are_reported():
    with pytest.raises(ValidationError) as caught:
        validate({"sensor_type": "pressure", "value": "hot", "location": {"lat": 95}, "measured_at": "2026-11-27 18:00"})
    text = " ".join(caught.value.errors)
    for part in ("sensor_id: required", "unit: required", "sensor_type", "value: number", "location.lat", "location.lon", "measured_at"):
        assert part in text


def test_non_utc_time_is_rejected():
    with pytest.raises(ValidationError):
        validate(message(measured_at="2026-11-27T20:00:00+02:00"))


def test_camera_needs_object_key():
    with pytest.raises(ValidationError):
        validate(message(sensor_type="camera", unit="bytes", value=1000))


def test_ingest_checks_key_and_returns_400():
    assert ingest.handler({"headers": {"x-api-key": "wrong"}, "body": "{}"}, None)["statusCode"] == 401
    result = ingest.handler({"headers": {"X-Api-Key": "test-key"}, "body": json.dumps({"value": 1})}, None)
    assert result["statusCode"] == 400
    assert "details" in json.loads(result["body"])


def test_ingest_puts_message_to_queue(monkeypatch):
    sent = {}

    class FakeSqs:
        def send_message(self, **kwargs):
            sent.update(kwargs)
            return {"MessageId": "abc-123"}

    monkeypatch.setenv("QUEUE_URL", "https://sqs/queue")
    monkeypatch.setattr(ingest, "client", lambda name: FakeSqs())
    result = ingest.handler({"headers": {"x-api-key": "test-key"}, "body": json.dumps(message())}, None)
    assert result["statusCode"] == 202
    assert json.loads(result["body"]) == {"message_id": "abc-123"}
    assert json.loads(sent["MessageBody"]) == message()
    assert sent["MessageAttributes"]["sensor_type"]["StringValue"] == "temperature"


def test_upload_accepts_base64_body(monkeypatch):
    class FakeS3:
        def generate_presigned_url(self, operation, Params, ExpiresIn):
            return f"https://s3/{Params['Key']}"

    monkeypatch.setenv("IMAGES_BUCKET", "images")
    monkeypatch.setattr(upload, "client", lambda name: FakeS3())
    body = base64.b64encode(json.dumps({"sensor_id": "cam-01"}).encode()).decode()
    result = upload.handler({"headers": {"x-api-key": "test-key"}, "body": body, "isBase64Encoded": True}, None)
    assert result["statusCode"] == 200
    assert json.loads(result["body"])["object_key"].startswith("cameras/cam-01/")


def test_fahrenheit_is_converted_and_jump_flagged():
    result = process(message(value=69.8), previous_value=12.0)
    assert result["value"] == 21.0 and result["unit"] == "C"
    assert result["delta"] == 9.0
    assert result["is_anomaly"] and "jump" in result["anomaly_reason"]


def test_impossible_humidity_is_rejected():
    with pytest.raises(RejectedMessage):
        process(message(sensor_type="humidity", unit="%", value=150), previous_value=None)


def test_unknown_unit_is_rejected():
    with pytest.raises(RejectedMessage):
        process(message(unit="parrots"), previous_value=None)


@pytest.fixture
def fake_db(monkeypatch):
    stored = {}

    def latest_values(earliest):
        result = {}
        for sensor_id, moment in earliest.items():
            older = [(t, v) for (s, t), v in stored.items() if s == sensor_id and t < moment]
            if older:
                result[sensor_id] = max(older)[1]
        return result

    def insert_rows(rows):
        for row in rows:
            stored.setdefault((row["sensor_id"], row["measured_at"]), row["value"])

    monkeypatch.setattr(processor, "latest_values", latest_values)
    monkeypatch.setattr(processor, "insert_rows", insert_rows)
    monkeypatch.setattr(processor, "store_raw", lambda items: None)
    return stored


def test_processor_is_idempotent(fake_db):
    event = {"Records": [record(message(), "m-1")]}
    assert processor.handler(event, None) == {"batchItemFailures": []}
    assert processor.handler(event, None) == {"batchItemFailures": []}
    assert len(fake_db) == 1


def test_processor_chains_delta_inside_batch(fake_db, capsys):
    event = {"Records": [
        record(message(value=71.6, measured_at="2026-11-27T18:00:00.100Z"), "m-2"),
        record(message(value=69.8, measured_at="2026-11-27T18:00:00.000Z"), "m-1"),
    ]}
    processor.handler(event, None)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    processed = [line for line in lines if line["event"] == "processed"]
    assert [line["delta"] for line in processed] == [None, 1.0]


def test_bad_record_fails_alone(fake_db):
    event = {"Records": [
        record(message(), "good"),
        record(message(sensor_id="hum-01", sensor_type="humidity", unit="%", value=150), "bad", "3"),
        {"messageId": "broken", "body": "not json", "attributes": {}},
    ]}
    result = processor.handler(event, None)
    assert sorted(item["itemIdentifier"] for item in result["batchItemFailures"]) == ["bad", "broken"]
    assert list(fake_db) == [("temp-01", "2026-11-27T18:00:00.000Z")]


def test_database_error_fails_whole_batch(fake_db, monkeypatch):
    def broken(rows):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(processor, "insert_rows", broken)
    result = processor.handler({"Records": [record(message(), "m-1")]}, None)
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_history_validates_query():
    event = {
        "headers": {"x-api-key": "test-key"},
        "pathParameters": {"sensor_id": "temp-01"},
        "queryStringParameters": {"from": "2026-11-28T00:00:00Z", "to": "2026-11-27T00:00:00Z", "limit": "5000"},
    }
    result = history.handler(event, None)
    assert result["statusCode"] == 400
    details = json.loads(result["body"])["details"]
    assert any("limit" in item for item in details) and any("later" in item for item in details)


def test_history_returns_reverse_order(monkeypatch):
    captured = {}

    def fake_sql(statement, params):
        captured.update(params)
        return [{
            "sensor_id": "temp-01", "sensor_type": "temperature", "value": 21.0, "unit": "C",
            "raw_value": 69.8, "raw_unit": "F", "lat": 49.84, "lon": 24.03,
            "measured_at": "2026-11-27T18:00:00.000Z", "delta": 0.1, "is_anomaly": False,
            "anomaly_reason": None, "object_key": None,
        }]

    monkeypatch.setattr(history, "sql", fake_sql)
    event = {
        "headers": {"x-api-key": "test-key"},
        "pathParameters": {"sensor_id": "temp-01"},
        "queryStringParameters": {"from": "2026-11-27T17:00:00Z", "to": "2026-11-27T19:00:00Z", "limit": "10"},
    }
    result = history.handler(event, None)
    assert result["statusCode"] == 200
    body = json.loads(result["body"])
    assert body[0]["value"] == 21.0 and body[0]["location"] == {"lat": 49.84, "lon": 24.03}
    assert captured == {
        "sensor_id": "temp-01",
        "time_from": "2026-11-27T17:00:00.000Z",
        "time_to": "2026-11-27T19:00:00.000Z",
        "row_limit": 10,
    }
    assert "ORDER BY measured_at DESC" in history.SELECT


class FakeConnection:
    def __init__(self, fail_on=None, broken=False):
        self.calls = []
        self.columns = None
        self.row_count = 0
        self.fail_on = fail_on
        self.broken = broken
        self.closed = False

    def run(self, statement, **params):
        import pg8000.exceptions

        if self.broken:
            raise pg8000.exceptions.InterfaceError("network error")
        self.calls.append((statement, params))
        if self.fail_on and self.fail_on in statement:
            raise RuntimeError("duplicate value")
        if statement.startswith("SELECT"):
            self.columns = [{"name": "sensor_id"}, {"name": "value"}]
            return [["temp-01", 21.5]]
        self.columns = None
        self.row_count = 1
        return None

    def close(self):
        self.closed = True


def use_connections(monkeypatch, *connections):
    import common

    queue = list(connections)
    monkeypatch.setattr(common, "_connection", None)
    monkeypatch.setattr(common, "_connect", lambda: queue.pop(0))
    return common


def test_sql_returns_rows_as_dicts(monkeypatch):
    common = use_connections(monkeypatch, FakeConnection())
    rows = common.sql("SELECT sensor_id, value FROM measurements WHERE sensor_id = :sensor_id", {"sensor_id": "temp-01"})
    assert rows == [{"sensor_id": "temp-01", "value": 21.5}]


def test_sql_reconnects_after_network_error(monkeypatch):
    broken, fresh = FakeConnection(broken=True), FakeConnection()
    common = use_connections(monkeypatch, broken, fresh)
    assert common.sql("SELECT 1") == [{"sensor_id": "temp-01", "value": 21.5}]
    assert broken.closed and common._connection is fresh


def test_sql_batch_is_one_transaction(monkeypatch):
    connection = FakeConnection(fail_on="INSERT")
    common = use_connections(monkeypatch, connection)
    with pytest.raises(RuntimeError):
        common.sql_batch("INSERT INTO measurements VALUES (:a)", [{"a": 1}, {"a": 2}])
    assert [call[0] for call in connection.calls] == ["BEGIN", "INSERT INTO measurements VALUES (:a)", "ROLLBACK"]
