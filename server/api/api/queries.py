# nazwa w API -> interwał
BUCKETS = {
    "1m": "1 minute",
    "5m": "5 minutes",
    "15m": "15 minutes",
    "1h": "1 hour",
    "1d": "1 day",
}

DEVICES = """
SELECT DISTINCT ON (device_id, quantity)
       device_id, sensor_type, location, quantity, kind, unit, ts AS last_ts
FROM measurements
WHERE ts > now() - %(window)s::interval
ORDER BY device_id, quantity, ts DESC
"""

LATEST = """
SELECT DISTINCT ON (device_id, quantity)
       device_id, sensor_type, location, quantity, kind, unit, ts,
       value_num, value_bool, value_text, quality_status, quality_flags, uncertainty
FROM measurements
WHERE ts > now() - %(window)s::interval
  AND (%(location)s::text IS NULL OR location = %(location)s)
  AND (%(device_id)s::text IS NULL OR device_id = %(device_id)s)
ORDER BY device_id, quantity, ts DESC
"""

SERIES_RAW = """
SELECT ts, value_num, value_bool, value_text, quality_status, quality_flags, uncertainty
FROM measurements
WHERE device_id = %(device_id)s AND quantity = %(quantity)s
  AND ts >= %(start)s AND ts < %(end)s
ORDER BY ts
LIMIT %(limit)s
"""

# agregacja na żywo; dla bool avg = udział czasu w true
SERIES_BUCKET = """
SELECT time_bucket(%(bucket)s::interval, ts) AS ts,
       avg(coalesce(value_num, value_bool::int)) AS avg,
       min(coalesce(value_num, value_bool::int)) AS min,
       max(coalesce(value_num, value_bool::int)) AS max,
       count(*) AS n
FROM measurements
WHERE device_id = %(device_id)s AND quantity = %(quantity)s
  AND ts >= %(start)s AND ts < %(end)s
  AND (value_num IS NOT NULL OR value_bool IS NOT NULL)
GROUP BY 1
ORDER BY 1
"""

EVENTS = """
SELECT ts, device_id, quantity, kind, value_bool, value_text, value_num
FROM measurements
WHERE kind IN ('event', 'state')
  AND ts >= %(start)s AND ts < %(end)s
  AND (%(device_id)s::text IS NULL OR device_id = %(device_id)s)
ORDER BY ts DESC
LIMIT %(limit)s
"""

ADAPTERS = """
SELECT DISTINCT ON (location, adapter) location, adapter, state, ts
FROM adapter_status
ORDER BY location, adapter, ts DESC
"""

REJECTED = """
SELECT received, topic, error, payload FROM rejected ORDER BY received DESC LIMIT %(limit)s
"""

ANOMALIES = """
SELECT ts, coalesce(ts_end, ts) AS ts_end, detected_at, location, device_id, quantity, value, method, score,
       threshold, detail
FROM anomalies
WHERE coalesce(ts_end, ts) >= %(start)s AND ts < %(end)s
  AND (%(device_id)s::text IS NULL OR device_id = %(device_id)s)
  AND (%(quantity)s::text IS NULL OR quantity = %(quantity)s)
ORDER BY ts DESC
LIMIT %(limit)s
"""

# ostatni made_at
PREDICTIONS_LATEST = """
SELECT made_at, target_ts, horizon_min, method, value, lower, upper
FROM predictions
WHERE device_id = %(device_id)s AND quantity = %(quantity)s
  AND made_at = (SELECT max(made_at) FROM predictions WHERE device_id = %(device_id)s AND quantity = %(quantity)s)
ORDER BY method, horizon_min
"""

# MAE, RMSE, bias, pokrycie 95%
PREDICTION_ACCURACY = """
SELECT method, horizon_min, count(*) AS n,
       avg(abs(value - actual)) AS mae,
       sqrt(avg((value - actual) ^ 2)) AS rmse,
       avg(value - actual) AS bias,
       avg(CASE WHEN actual BETWEEN lower AND upper THEN 1.0 ELSE 0.0 END) AS coverage
FROM predictions
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND actual IS NOT NULL AND target_ts >= %(start)s
GROUP BY method, horizon_min
ORDER BY horizon_min, mae
"""

# schemat też w analytics/settings.py
SETTINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS sensor_settings (
    device_id   text        NOT NULL,
    quantity    text        NOT NULL,
    in_fusion   boolean     NOT NULL DEFAULT true,
    anomaly_off text[]      NOT NULL DEFAULT '{}',
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, quantity)
)
"""

SETTINGS = "SELECT device_id, quantity, in_fusion, anomaly_off FROM sensor_settings ORDER BY device_id, quantity"

SETTINGS_UPSERT = """
INSERT INTO sensor_settings (device_id, quantity, in_fusion, anomaly_off)
VALUES (%(device_id)s, %(quantity)s, %(in_fusion)s, %(anomaly_off)s)
ON CONFLICT (device_id, quantity) DO UPDATE SET in_fusion = EXCLUDED.in_fusion, anomaly_off = EXCLUDED.anomaly_off,
    updated_at = now()
RETURNING device_id
"""

SETTINGS_DELETE = "DELETE FROM sensor_settings WHERE device_id = %(device_id)s AND quantity = %(quantity)s RETURNING device_id"

# schemat też w analytics/control.py i ingest/control.py
CONTROL_SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    id        bigserial   PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    location  text        NOT NULL,
    actuator  text        NOT NULL,
    action    text        NOT NULL,
    source    text        NOT NULL,
    rule      text,
    mode      text,
    reason    text,
    status    text        NOT NULL DEFAULT 'pending',
    sent_ts   timestamptz,
    ack_ts    timestamptz,
    ack_state text,
    error     text
);
CREATE INDEX IF NOT EXISTS commands_actuator ON commands (location, actuator, ts DESC);
CREATE TABLE IF NOT EXISTS control_rules (
    rule    text    PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT true,
    mode    text
);
"""

COMMAND_COLUMNS = "id, ts, location, actuator, action, source, rule, mode, reason, status, sent_ts, ack_ts, ack_state, error"

# krótkie okno = TimescaleDB czyta tylko najnowszy chunk
CONTROL_LOCATIONS = """
SELECT location FROM measurements WHERE sensor_type = 'fusion' AND ts > now() - interval '1 hour'
UNION SELECT location FROM commands
ORDER BY 1
"""

# ostatnie polecenie (bez cienia) i ostatnie potwierdzone
CONTROL_LAST = f"""
SELECT DISTINCT ON (location, actuator) {COMMAND_COLUMNS} FROM commands
WHERE status <> 'shadow' ORDER BY location, actuator, ts DESC, id DESC
"""
CONTROL_ACKED = """
SELECT DISTINCT ON (location, actuator) location, actuator, ack_state, ack_ts FROM commands
WHERE status = 'acked' ORDER BY location, actuator, ack_ts DESC, id DESC
"""
CONTROL_MANUAL = "SELECT location, actuator, max(ts) AS ts FROM commands WHERE source = 'manual' GROUP BY 1, 2"

# po (device_id, quantity, ts), żeby trafić w indeks
CONTROL_ADVICE = """
SELECT l.location, q.quantity, a.value_bool, a.ts, a.raw
FROM unnest(%(locations)s::text[]) AS l(location)
CROSS JOIN unnest(%(quantities)s::text[]) AS q(quantity)
CROSS JOIN LATERAL (
    SELECT value_bool, ts, raw FROM measurements m
    WHERE m.device_id = 'sterowanie-' || l.location AND m.quantity = q.quantity AND m.ts > now() - interval '1 day'
    ORDER BY m.ts DESC LIMIT 1
) a
"""

CONTROL_RULES = "SELECT rule, enabled, mode FROM control_rules"

CONTROL_RULE_UPSERT = """
INSERT INTO control_rules (rule, enabled, mode) VALUES (%(rule)s, %(enabled)s, %(mode)s)
ON CONFLICT (rule) DO UPDATE SET enabled = EXCLUDED.enabled, mode = EXCLUDED.mode
RETURNING rule
"""

COMMANDS = f"""
SELECT {COMMAND_COLUMNS} FROM commands
WHERE (%(location)s::text IS NULL OR location = %(location)s)
  AND (%(shadow)s OR status <> 'shadow')
ORDER BY ts DESC, id DESC
LIMIT %(limit)s
"""

COMMAND_INSERT = f"""
INSERT INTO commands (location, actuator, action, source, reason)
VALUES (%(location)s, %(actuator)s, %(action)s, 'manual', %(reason)s)
RETURNING {COMMAND_COLUMNS}
"""
