-- anomalie (analytics tworzy też przy starcie)
CREATE TABLE IF NOT EXISTS anomalies (
    ts          timestamptz NOT NULL,          -- dla missing: ostatni pomiar
    detected_at timestamptz NOT NULL DEFAULT now(),
    location    text        NOT NULL,
    device_id   text        NOT NULL,
    quantity    text        NOT NULL,
    value       double precision,
    method      text        NOT NULL,          -- range, spike, zscore, stuck, missing
    score       double precision NOT NULL,
    threshold   double precision NOT NULL,
    detail      text,
    UNIQUE (device_id, quantity, ts, method)
);
CREATE INDEX IF NOT EXISTS anomalies_ts ON anomalies (ts DESC);
-- ts_end: koniec epizodu
ALTER TABLE anomalies ADD COLUMN IF NOT EXISTS ts_end timestamptz;
