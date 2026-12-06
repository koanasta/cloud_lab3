import base64
import json
import os
import uuid

from common import authorized, client, now, response
from validation import SENSOR_ID

URL_TTL_SECONDS = 600
CONTENT_TYPE = "image/jpeg"


def handler(event, context):
    if not authorized(event):
        return response(401, {"error": "missing or invalid x-api-key"})

    body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return response(400, {"error": "body is not valid JSON"})

    sensor_id = payload.get("sensor_id") if isinstance(payload, dict) else None
    if not (isinstance(sensor_id, str) and SENSOR_ID.match(sensor_id)):
        return response(400, {"error": "sensor_id: letters, digits, '-' or '_'"})

    object_key = f"cameras/{sensor_id}/{now():%Y/%m/%d}/{uuid.uuid4()}.jpg"
    upload_url = client("s3").generate_presigned_url(
        "put_object",
        Params={"Bucket": os.environ["IMAGES_BUCKET"], "Key": object_key, "ContentType": CONTENT_TYPE},
        ExpiresIn=URL_TTL_SECONDS,
    )
    return response(200, {
        "object_key": object_key,
        "upload_url": upload_url,
        "method": "PUT",
        "headers": {"content-type": CONTENT_TYPE},
        "expires_in": URL_TTL_SECONDS,
    })
