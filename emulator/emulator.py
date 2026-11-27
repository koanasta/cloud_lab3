import asyncio
import io
import logging
import os
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import aiohttp

log = logging.getLogger("emulator")


def env(name, default):
    return os.environ.get(name, default)


def interval_ms(name, default):
    value = int(env(name, default))
    if not 20 <= value <= 100:
        sys.exit(f"{name}={value}: interval must be between 20 and 100 ms")
    return value


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Stats:
    sent: int = 0
    errors: int = 0
    last_error: str = ""


@dataclass
class Sensor:
    sensor_id: str
    sensor_type: str
    unit: str
    interval_s: float
    lat: float
    lon: float
    level: float
    step: float
    low: float
    high: float
    spike: float
    stats: Stats = field(default_factory=Stats)

    def measure(self, anomaly_rate):
        self.level = min(self.high, max(self.low, self.level + random.uniform(-self.step, self.step)))
        value = self.level
        if random.random() < anomaly_rate:
            value += self.spike
        return {
            "sensor_id": self.sensor_id,
            "sensor_type": self.sensor_type,
            "value": round(value, 2),
            "unit": self.unit,
            "location": {"lat": self.lat, "lon": self.lon},
            "measured_at": utc_now(),
        }


def build_sensors():
    temperature_unit = env("TEMPERATURE_UNIT", "F")
    base_temperature = 21.0 * 9 / 5 + 32 if temperature_unit == "F" else 21.0
    return [
        Sensor(env("TEMPERATURE_ID", "temp-01"), "temperature", temperature_unit,
               interval_ms("TEMPERATURE_INTERVAL_MS", "50") / 1000, 49.8397, 24.0297,
               base_temperature, 0.05, base_temperature - 5, base_temperature + 5, 30.0),
        Sensor(env("HUMIDITY_ID", "hum-01"), "humidity", "%",
               interval_ms("HUMIDITY_INTERVAL_MS", "70") / 1000, 49.8419, 24.0315,
               45.0, 0.1, 30.0, 70.0, 25.0),
        Sensor(env("LIGHT_ID", "light-01"), "light", "lx",
               interval_ms("LIGHT_INTERVAL_MS", "100") / 1000, 49.8351, 24.0144,
               500.0, 5.0, 200.0, 900.0, 120000.0),
    ]


async def post(session, url, payload, stats):
    try:
        async with session.post(url, json=payload) as resp:
            if resp.status == 202:
                stats.sent += 1
                return await resp.json()
            stats.errors += 1
            stats.last_error = f"HTTP {resp.status}: {(await resp.text())[:200]}"
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        stats.errors += 1
        stats.last_error = repr(error)[:200]
    return None


async def limited(limiter, coroutine):
    async with limiter:
        return await coroutine


async def run_sensor(sensor, session, url, stop_at, limiter, anomaly_rate):
    loop = asyncio.get_running_loop()
    pending = set()
    next_at = loop.time()
    while loop.time() < stop_at:
        task = asyncio.create_task(limited(limiter, post(session, url, sensor.measure(anomaly_rate), sensor.stats)))
        pending.add(task)
        task.add_done_callback(pending.discard)
        next_at += sensor.interval_s
        await asyncio.sleep(max(0.0, next_at - loop.time()))
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def make_image(sensor_id):
    from PIL import Image, ImageDraw

    width, height = 640, 480
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    shade = random.randint(40, 200)
    for y in range(height):
        draw.line([(0, y), (width, y)], fill=(shade, (y * 255) // height, 255 - shade))
    for _ in range(12):
        x, y = random.randint(0, width), random.randint(0, height)
        r = random.randint(10, 60)
        draw.ellipse([x - r, y - r, x + r, y + r], outline=(255, 255, 255), width=3)
    draw.rectangle([0, 0, width, 40], fill=(0, 0, 0))
    draw.text((10, 12), f"{sensor_id}  {utc_now()}", fill=(255, 255, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


async def run_camera(session, base_url, stop_at, stats):
    sensor_id = env("CAMERA_ID", "cam-01")
    low, high = int(env("CAMERA_MIN_INTERVAL_S", "10")), int(env("CAMERA_MAX_INTERVAL_S", "30"))
    loop = asyncio.get_running_loop()
    while loop.time() < stop_at:
        try:
            async with session.post(f"{base_url}/uploads", json={"sensor_id": sensor_id}) as resp:
                resp.raise_for_status()
                ticket = await resp.json()
            image = await asyncio.to_thread(make_image, sensor_id)
            async with session.put(ticket["upload_url"], data=image, headers=ticket["headers"],
                                   skip_auto_headers=["Content-Type"]) as resp:
                resp.raise_for_status()
            message = {
                "sensor_id": sensor_id,
                "sensor_type": "camera",
                "value": len(image),
                "unit": "bytes",
                "location": {"lat": 49.8383, "lon": 24.0232},
                "measured_at": utc_now(),
                "object_key": ticket["object_key"],
            }
            result = await post(session, f"{base_url}/measurements", message, stats)
            if result:
                log.info("camera %s uploaded %s (%d bytes)", sensor_id, ticket["object_key"], len(image))
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError) as error:
            stats.errors += 1
            stats.last_error = repr(error)[:200]
        await asyncio.sleep(random.randint(low, high))


async def report(sensors, camera_stats, started, every):
    previous = {sensor.sensor_id: 0 for sensor in sensors}
    while True:
        await asyncio.sleep(every)
        report_once(sensors, camera_stats, started, previous, every)


def report_once(sensors, camera_stats, started, previous=None, every=None):
    elapsed = time.monotonic() - started
    for sensor in sensors:
        rate = ""
        if previous is not None:
            rate = f" rate={(sensor.stats.sent - previous[sensor.sensor_id]) / every:.1f}/s"
            previous[sensor.sensor_id] = sensor.stats.sent
        line = f"{sensor.sensor_id:<10} {sensor.sensor_type:<11} sent={sensor.stats.sent:<7} errors={sensor.stats.errors}{rate}"
        if sensor.stats.last_error:
            line += f" last_error={sensor.stats.last_error}"
        log.info(line)
    if camera_stats is not None:
        log.info("cam        camera      sent=%-7d errors=%d %s", camera_stats.sent, camera_stats.errors, camera_stats.last_error)
    total_sent = sum(s.stats.sent for s in sensors) + (camera_stats.sent if camera_stats else 0)
    total_errors = sum(s.stats.errors for s in sensors) + (camera_stats.errors if camera_stats else 0)
    log.info("total after %.0fs: sent=%d errors=%d", elapsed, total_sent, total_errors)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    base_url = env("API_URL", "http://localhost:8080").rstrip("/")
    api_key = env("API_KEY", "")
    if not api_key:
        sys.exit("API_KEY is not set")
    duration = int(env("DURATION_SECONDS", "300"))
    anomaly_rate = float(env("ANOMALY_RATE", "0.01"))
    camera_enabled = env("CAMERA_ENABLED", "false").lower() == "true"

    sensors = build_sensors()
    for sensor in sensors:
        log.info("sensor %s (%s, %s) every %d ms", sensor.sensor_id, sensor.sensor_type, sensor.unit,
                 round(sensor.interval_s * 1000))
    log.info("sending to %s/measurements for %d s, camera=%s", base_url, duration, camera_enabled)

    timeout = aiohttp.ClientTimeout(total=10)
    connector = aiohttp.TCPConnector(limit=int(env("MAX_IN_FLIGHT", "50")))
    limiter = asyncio.Semaphore(int(env("MAX_IN_FLIGHT", "50")))
    camera_stats = Stats() if camera_enabled else None
    started = time.monotonic()

    async with aiohttp.ClientSession(headers={"x-api-key": api_key}, timeout=timeout, connector=connector) as session:
        stop_at = asyncio.get_running_loop().time() + duration
        reporter = asyncio.create_task(report(sensors, camera_stats, started, int(env("LOG_EVERY_SECONDS", "5"))))
        jobs = [run_sensor(sensor, session, f"{base_url}/measurements", stop_at, limiter, anomaly_rate) for sensor in sensors]
        if camera_enabled:
            jobs.append(run_camera(session, base_url, stop_at, camera_stats))
        try:
            await asyncio.gather(*jobs)
        finally:
            reporter.cancel()
            log.info("finished")
            report_once(sensors, camera_stats, started)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
