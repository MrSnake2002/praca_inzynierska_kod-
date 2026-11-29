-- schemat TimescaleDB, wykonywany przy pierwszym starcie
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- wiersz = rekord kanoniczny, wartość w jednej z trzech kolumn
CREATE TABLE measurements (
    ts             timestamptz      NOT NULL,  -- ts_event: chwila pomiaru
    ts_ingest      timestamptz      NOT NULL,  -- chwila utworzenia rekordu przez adapter
    ts_db          timestamptz      NOT NULL DEFAULT now(),
    location       text             NOT NULL,
    device_id      text             NOT NULL,
    sensor_type    text             NOT NULL,
    quantity       text             NOT NULL,
    kind           text             NOT NULL,
    value_num      double precision,
    value_bool     boolean,
    value_text     text,
    unit           text,
    seq            integer          NOT NULL,
    quality_status text             NOT NULL,
    quality_flags  text[]           NOT NULL DEFAULT '{}',
    uncertainty    double precision,
    adapter        text             NOT NULL,
    protocol       text             NOT NULL,
    raw            text
);
SELECT create_hypertable('measurements', 'ts', chunk_time_interval => INTERVAL '1 day');

-- QoS 1 może zdublować wiadomość
CREATE UNIQUE INDEX measurements_dedup ON measurements (device_id, quantity, seq, ts);
CREATE INDEX measurements_series ON measurements (device_id, quantity, ts DESC);

-- odrzucone przez walidację
CREATE TABLE rejected (
    received timestamptz NOT NULL DEFAULT now(),
    topic    text        NOT NULL,
    payload  text        NOT NULL,
    error    text        NOT NULL
);

-- online/offline (Last Will)
CREATE TABLE adapter_status (
    ts       timestamptz NOT NULL DEFAULT now(),
    location text        NOT NULL,
    adapter  text        NOT NULL,
    state    text        NOT NULL
);

-- średnie 1 min do wykresów
CREATE MATERIALIZED VIEW measurements_1m
WITH (timescaledb.continuous) AS
SELECT time_bucket('1 minute', ts) AS bucket,
       device_id, quantity,
       avg(value_num) AS avg, min(value_num) AS min, max(value_num) AS max,
       count(*) AS n
FROM measurements
WHERE value_num IS NOT NULL
GROUP BY bucket, device_id, quantity
WITH NO DATA;

SELECT add_continuous_aggregate_policy('measurements_1m',
    start_offset => INTERVAL '1 hour', end_offset => INTERVAL '1 minute',
    schedule_interval => INTERVAL '1 minute');
