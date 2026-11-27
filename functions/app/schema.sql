CREATE TABLE IF NOT EXISTS measurements (
    id             bigserial PRIMARY KEY,
    message_id     text             NOT NULL,
    sensor_id      text             NOT NULL,
    sensor_type    text             NOT NULL CHECK (sensor_type IN ('temperature', 'humidity', 'light', 'camera')),
    value          double precision NOT NULL,
    unit           text             NOT NULL,
    raw_value      double precision NOT NULL,
    raw_unit       text             NOT NULL,
    lat            double precision NOT NULL,
    lon            double precision NOT NULL,
    measured_at    timestamptz      NOT NULL,
    received_at    timestamptz      NOT NULL DEFAULT now(),
    delta          double precision,
    is_anomaly     boolean          NOT NULL DEFAULT false,
    anomaly_reason text,
    object_key     text,
    CONSTRAINT measurements_sensor_time_key UNIQUE (sensor_id, measured_at)
);

CREATE INDEX IF NOT EXISTS measurements_anomaly_idx
    ON measurements (sensor_type, measured_at DESC)
    WHERE is_anomaly;
