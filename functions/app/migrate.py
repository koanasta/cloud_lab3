import json
import os
import time

from botocore.exceptions import ClientError

from common import sql

SCHEMA = os.path.join(os.path.dirname(__file__), "schema.sql")


def statements():
    with open(SCHEMA, encoding="utf-8") as source:
        return [part.strip() for part in source.read().split(";") if part.strip()]


def handler(event, context):
    applied = 0
    for statement in statements():
        for attempt in range(12):
            try:
                sql(statement)
                break
            except ClientError as error:
                if attempt == 11:
                    raise
                print(json.dumps({"event": "migration_retry", "error": str(error)}))
                time.sleep(5)
        applied += 1
    columns = sql(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'measurements' ORDER BY ordinal_position"
    )
    return {"applied": applied, "columns": [row["column_name"] for row in columns]}
