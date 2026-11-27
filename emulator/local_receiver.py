import json
import os
import sys
import threading
import time
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "functions", "app"))
from validation import ValidationError, validate

API_KEY = os.environ.get("API_KEY", "local-key")
PORT = int(os.environ.get("PORT", "8080"))
accepted = Counter()
rejected = Counter()
blobs = {}
lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        return self.rfile.read(int(self.headers.get("content-length", 0)))

    def do_POST(self):
        body = self.read_body()
        if self.headers.get("x-api-key") != API_KEY:
            return self.reply(401, {"error": "missing or invalid x-api-key"})
        if self.path == "/uploads":
            key = f"cameras/{json.loads(body)['sensor_id']}/{uuid.uuid4()}.jpg"
            return self.reply(200, {
                "object_key": key,
                "upload_url": f"http://localhost:{PORT}/blob/{key}",
                "method": "PUT",
                "headers": {"content-type": "image/jpeg"},
                "expires_in": 600,
            })
        if self.path != "/measurements":
            return self.reply(404, {"error": "not found"})
        try:
            message = validate(json.loads(body))
        except (ValidationError, json.JSONDecodeError) as error:
            with lock:
                rejected["invalid"] += 1
            return self.reply(400, {"error": "validation failed", "details": getattr(error, "errors", [str(error)])})
        with lock:
            accepted[message["sensor_id"]] += 1
        return self.reply(202, {"message_id": str(uuid.uuid4())})

    def do_PUT(self):
        if not self.path.startswith("/blob/"):
            return self.reply(404, {"error": "not found"})
        blobs[self.path[6:]] = len(self.read_body())
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def report():
    while True:
        time.sleep(5)
        with lock:
            print(f"{time.strftime('%H:%M:%S')} accepted={dict(accepted)} rejected={dict(rejected)} blobs={len(blobs)}", flush=True)


if __name__ == "__main__":
    threading.Thread(target=report, daemon=True).start()
    print(f"local receiver on http://localhost:{PORT}, x-api-key={API_KEY}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
