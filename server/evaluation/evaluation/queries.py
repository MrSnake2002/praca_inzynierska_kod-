# każde zapytanie bierze %(start)s i %(end)s

# dosłane z kolejki (ts_db - ts > LIVE_LIMIT) liczone osobno
LIVE_LIMIT_S = 120

LATENCY = f"""
SELECT adapter,
       count(*) AS n,
       count(*) FILTER (WHERE ts_db - ts > interval '{LIVE_LIMIT_S} seconds') AS delayed,
       percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY extract(epoch FROM ts_ingest - ts))
           FILTER (WHERE ts_db - ts <= interval '{LIVE_LIMIT_S} seconds') AS edge,
       percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY extract(epoch FROM ts_db - ts_ingest))
           FILTER (WHERE ts_db - ts <= interval '{LIVE_LIMIT_S} seconds') AS transport,
       percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY extract(epoch FROM ts_db - ts))
           FILTER (WHERE ts_db - ts <= interval '{LIVE_LIMIT_S} seconds') AS total,
       min(extract(epoch FROM ts_db - ts)) AS total_min,
       max(extract(epoch FROM ts_db - ts)) AS total_max
FROM measurements
WHERE ts >= %(start)s AND ts < %(end)s AND adapter <> 'analytics'
GROUP BY adapter
ORDER BY adapter
"""

LATENCY_SAMPLES = f"""
SELECT adapter, extract(epoch FROM ts_db - ts) AS total
FROM measurements
WHERE ts >= %(start)s AND ts < %(end)s AND adapter <> 'analytics'
  AND ts_db - ts <= interval '{LIVE_LIMIT_S} seconds'
"""

# wiadomość = jeden seq
MESSAGES = """
SELECT device_id, adapter, seq
FROM measurements
WHERE ts >= %(start)s AND ts < %(end)s AND adapter <> 'analytics'
GROUP BY device_id, adapter, seq, ts
ORDER BY device_id, ts
"""

# luka > max(15 min, 5 x typowy odstęp)
GAPS = """
WITH g AS (
    SELECT device_id, quantity,
           extract(epoch FROM ts - lag(ts) OVER (PARTITION BY device_id, quantity ORDER BY ts)) AS gap
    FROM measurements
    WHERE ts >= %(start)s AND ts < %(end)s AND adapter <> 'analytics' AND kind = 'measurement'
), m AS (
    SELECT device_id, quantity, count(*) + 1 AS n,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY gap) AS median_gap,
           max(gap) AS max_gap
    FROM g WHERE gap IS NOT NULL
    GROUP BY device_id, quantity
)
SELECT m.device_id, m.quantity, m.n, m.median_gap, m.max_gap,
       count(*) FILTER (WHERE g.gap > greatest(900, 5 * m.median_gap)) AS gaps,
       coalesce(sum(g.gap) FILTER (WHERE g.gap > greatest(900, 5 * m.median_gap)), 0) AS gap_s
FROM m JOIN g USING (device_id, quantity)
GROUP BY m.device_id, m.quantity, m.n, m.median_gap, m.max_gap
ORDER BY m.device_id, m.quantity
"""

# przerwy serwera (broker dosyła potem zaległe)
ARRIVALS = """
SELECT ts_db FROM measurements
WHERE ts_db >= %(start)s AND ts_db < %(end)s AND adapter <> 'analytics'
ORDER BY ts_db
"""

RECOVERED = f"""
SELECT count(*) AS recovered, min(ts) AS first_ts, max(ts) AS last_ts
FROM measurements
WHERE ts >= %(gap_start)s AND ts < %(gap_end)s AND ts_db >= %(gap_end)s
  AND ts_db - ts > interval '{LIVE_LIMIT_S} seconds' AND adapter <> 'analytics'
"""

RATE_BEFORE = """
SELECT count(*) / 60.0 AS per_min FROM measurements
WHERE ts >= %(gap_start)s - interval '1 hour' AND ts < %(gap_start)s AND adapter <> 'analytics'
"""

# część nieodzyskana
TS_HOLE = """
WITH t AS (
    SELECT ts, lead(ts) OVER (ORDER BY ts) AS nxt FROM measurements
    WHERE ts >= %(gap_start)s - interval '5 minutes' AND ts < %(gap_end)s + interval '5 minutes'
      AND adapter <> 'analytics'
)
SELECT ts AS hole_start, nxt AS hole_end, extract(epoch FROM nxt - ts) AS hole_s
FROM t WHERE nxt IS NOT NULL ORDER BY nxt - ts DESC LIMIT 1
"""

ADAPTER_STATUS = """
SELECT ts, location, adapter, state FROM adapter_status
WHERE ts >= %(start)s AND ts < %(end)s ORDER BY ts
"""

REJECTED = """
SELECT left(error, 120) AS error, count(*) AS n, min(received) AS first, max(received) AS last
FROM rejected WHERE received >= %(start)s AND received < %(end)s
GROUP BY 1 ORDER BY n DESC
"""

FUSION = """
SELECT device_id, quantity, count(*) AS n,
       avg(value_num) AS mean, avg(uncertainty) AS mean_uncertainty,
       avg(CASE WHEN 'inconsistent' = ANY(quality_flags) THEN 1.0 ELSE 0.0 END) AS inconsistent,
       avg(CASE WHEN 'single_source' = ANY(quality_flags) THEN 1.0 ELSE 0.0 END) AS single_source,
       avg(CASE WHEN EXISTS (SELECT 1 FROM unnest(quality_flags) f WHERE f LIKE 'rejected:%%')
                THEN 1.0 ELSE 0.0 END) AS with_rejection
FROM measurements
WHERE ts >= %(start)s AND ts < %(end)s AND adapter = 'analytics' AND value_num IS NOT NULL
GROUP BY device_id, quantity
ORDER BY device_id, quantity
"""

FUSION_REJECTIONS = """
SELECT m.device_id AS fusion, m.quantity, substr(f, 10) AS sensor, count(*) AS n
FROM measurements m, unnest(m.quality_flags) AS f
WHERE m.ts >= %(start)s AND m.ts < %(end)s AND m.adapter = 'analytics' AND f LIKE 'rejected:%%'
GROUP BY 1, 2, 3
ORDER BY n DESC
"""

# odchylenie czujnika od fuzji
SENSOR_VS_FUSION = """
WITH s AS (
    SELECT location, device_id, quantity, time_bucket('1 minute', ts) AS b, avg(value_num) AS v
    FROM measurements
    WHERE ts >= %(start)s AND ts < %(end)s AND quantity IN ('temperature', 'humidity')
      AND value_num IS NOT NULL
    GROUP BY 1, 2, 3, 4
)
SELECT s.device_id, s.quantity, count(*) AS n,
       avg(s.v - f.v) AS bias, stddev(s.v - f.v) AS sd, avg(abs(s.v - f.v)) AS mean_abs
FROM s JOIN s f ON f.location = s.location AND f.quantity = s.quantity AND f.b = s.b
                AND f.device_id = 'fusion-' || s.location
WHERE s.device_id NOT LIKE 'fusion-%%'
GROUP BY s.device_id, s.quantity
ORDER BY s.quantity, s.device_id
"""

ANOMALIES = """
SELECT device_id, quantity, method, count(*) AS episodes,
       sum(extract(epoch FROM coalesce(ts_end, ts) - ts)) AS total_s,
       max(score / nullif(threshold, 0)) AS max_ratio
FROM anomalies
WHERE ts >= %(start)s AND ts < %(end)s
GROUP BY device_id, quantity, method
ORDER BY device_id, quantity, method
"""

FORECAST = """
SELECT device_id, quantity, method, horizon_min, count(*) AS n,
       avg(abs(value - actual)) AS mae,
       sqrt(avg((value - actual) ^ 2)) AS rmse,
       avg(value - actual) AS bias,
       avg(CASE WHEN actual BETWEEN lower AND upper THEN 1.0 ELSE 0.0 END) AS coverage
FROM predictions
WHERE target_ts >= %(start)s AND target_ts < %(end)s AND actual IS NOT NULL
GROUP BY device_id, quantity, method, horizon_min
ORDER BY device_id, quantity, horizon_min, method
"""

# T2: pierwszy pomiar urządzenia
FIRST_SEEN = """
SELECT device_id, min(adapter) AS adapter, min(ts) AS first_ts, min(ts_db) AS first_db, count(*) AS n,
       array_agg(DISTINCT quantity ORDER BY quantity) AS quantities
FROM measurements
WHERE ts >= %(start)s AND ts < %(end)s AND adapter <> 'analytics'
GROUP BY device_id
ORDER BY first_db
"""

# T6: ujemne ts_db - ts_ingest = zegar laptopa za RPi
CLOCKS = f"""
SELECT adapter, count(*) AS n,
       count(*) FILTER (WHERE ts_db < ts_ingest) AS negative,
       min(extract(epoch FROM ts_db - ts_ingest)) AS transport_min,
       percentile_cont(0.01) WITHIN GROUP (ORDER BY extract(epoch FROM ts_db - ts_ingest)) AS transport_p1
FROM measurements
WHERE ts >= %(start)s AND ts < %(end)s AND adapter <> 'analytics'
  AND ts_db - ts <= interval '{LIVE_LIMIT_S} seconds'
GROUP BY adapter
ORDER BY adapter
"""

# T6: dryf zegara Arduino w ppm (nachylenie odbiór - millis/1000)
ARDUINO_DRIFT = """
WITH s AS (
    SELECT DISTINCT ON (seq, ts) ts_ingest, split_part(raw, ',', 3)::bigint AS ms
    FROM measurements
    WHERE ts >= %(start)s AND ts < %(end)s AND protocol LIKE '%%serial%%' AND raw ~ '^[^,]+,[0-9]+,[0-9]+,'
    ORDER BY seq, ts
), r AS (
    SELECT *, CASE WHEN ms < lag(ms) OVER (ORDER BY ts_ingest) THEN 1 ELSE 0 END AS reset FROM s
), g AS (
    SELECT *, sum(reset) OVER (ORDER BY ts_ingest) AS segment FROM r
)
SELECT segment, count(*) AS n, min(ts_ingest) AS od, max(ts_ingest) AS do_,
       extract(epoch FROM max(ts_ingest) - min(ts_ingest)) / 3600 AS hours,
       regr_slope(extract(epoch FROM ts_ingest) - ms / 1000.0, extract(epoch FROM ts_ingest)) * 1e6 AS ppm
FROM g
GROUP BY segment
HAVING count(*) >= 100
ORDER BY segment
"""

# T11: decyzje obu trybów
CONTROL = """
SELECT rule, coalesce(mode, '-') AS mode, status = 'shadow' AS shadow, action, count(*) AS n,
       min(ts) AS first, max(ts) AS last
FROM commands
WHERE ts >= %(start)s AND ts < %(end)s AND source = 'auto'
GROUP BY 1, 2, 3, 4
ORDER BY 1, 2, 3, 4
"""

# czas pracy wentylatora per tryb
CONTROL_ON_TIME = """
WITH c AS (
    SELECT mode, ts, action, lead(ts) OVER (PARTITION BY mode ORDER BY ts) AS next_ts
    FROM commands
    WHERE ts >= %(start)s AND ts < %(end)s AND source = 'auto' AND rule = 'co2_ventilation'
)
SELECT mode, count(*) FILTER (WHERE action = 'on') AS switch_on,
       sum(extract(epoch FROM coalesce(next_ts, %(end)s) - ts)) FILTER (WHERE action = 'on') / 60 AS on_minutes
FROM c
GROUP BY mode
ORDER BY mode
"""
