import base64
import json
import os

from common import authorized, client, response
from validation import ValidationError, validate


def handler(event, context):
    if not authorized(event):
        return response(401, {"error": "missing or invalid x-api-key"})

    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return response(400, {"error": "body is not valid JSON"})

    try:
        message = validate(payload)
    except ValidationError as error:
        return response(400, {"error": "validation failed", "details": error.errors})

    result = client("sqs").send_message(
        QueueUrl=os.environ["QUEUE_URL"],
        MessageBody=json.dumps(message, ensure_ascii=False),
        MessageAttributes={
            "sensor_type": {"DataType": "String", "StringValue": message["sensor_type"]},
        },
    )
    return response(202, {"message_id": result["MessageId"]})
