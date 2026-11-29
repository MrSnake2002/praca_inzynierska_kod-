import logging
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from .forecast import forecast_all

log = logging.getLogger(__name__)

HORIZONS = [15, 30, 60]               # minut
HISTORY = timedelta(hours=3)
QUANTITIES = ("temperature", "humidity")

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    made_at     timestamptz NOT NULL,      -- chwila prognozy (pełna minuta)
    target_ts   timestamptz NOT NULL,      -- chwila, której dotyczy prognoza
    horizon_min integer     NOT NULL,
    device_id   text        NOT NULL,
    quantity    text        NOT NULL,
    method      text        NOT NULL,      -- naive, linear, holt
    value       double precision NOT NULL,
    lower       double precision NOT NULL,
    upper       double precision NOT NULL,
    actual      double precision,          -- uzupełniane po upływie horyzontu
    UNIQUE (device_id, quantity, method, made_at, horizon_min)
);
CREATE INDEX IF NOT EXISTS predictions_target ON predictions (device_id, quantity, target_ts);
"""

# średnia minutowa, luki do 5 min uzupełniane w kodzie
SERIES = """
SELECT time_bucket('1 minute', ts) AS t, avg(value_num) AS v FROM measurements
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND ts > %(since)s AND ts <= %(now)s
  AND value_num IS NOT NULL
GROUP BY 1 ORDER BY 1
"""

TARGETS = """
SELECT DISTINCT device_id, quantity FROM measurements
WHERE adapter = 'analytics' AND sensor_type = 'fusion' AND quantity = ANY(%(quantities)s) AND ts > %(since)s
"""

INSERT = """
INSERT INTO predictions (made_at, target_ts, horizon_min, device_id, quantity, method, value, lower, upper)
VALUES (%(made_at)s, %(target_ts)s, %(horizon)s, %(device_id)s, %(quantity)s, %(method)s, %(value)s, %(lower)s, %(upper)s)
ON CONFLICT DO NOTHING
"""

# rzeczywista = średnia z minuty docelowej
SCORE = """
UPDATE predictions p SET actual = m.v
FROM (
    SELECT device_id, quantity, time_bucket('1 minute', ts) AS t, avg(value_num) AS v
    FROM measurements
    WHERE adapter = 'analytics' AND ts > %(since)s AND value_num IS NOT NULL
    GROUP BY 1, 2, 3
) m
WHERE p.actual IS NULL AND p.target_ts <= %(now)s AND p.target_ts > %(since)s
  AND m.device_id = p.device_id AND m.quantity = p.quantity AND m.t = p.target_ts
"""


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA)


def fill_gaps(rows: list[dict], end: datetime, max_gap: int = 5) -> list[float] | None:
    # None, gdy brak świeżych danych; po długiej luce tylko część po niej
    if not rows or (end - rows[-1]["t"]) > timedelta(minutes=max_gap):
        return None
    values: list[float] = []
    prev_t = None
    for r in rows:
        if prev_t is not None:
            gap = int((r["t"] - prev_t).total_seconds() // 60) - 1
            if gap > max_gap:
                values = []
            else:
                values.extend([values[-1]] * gap)
        values.append(r["v"])
        prev_t = r["t"]
    return values


def run_once(conn: psycopg.Connection, now: datetime) -> int:
    made_at = now.replace(second=0, microsecond=0)
    written = 0
    with conn.cursor(row_factory=dict_row) as cur:
        targets = cur.execute(TARGETS, {"quantities": list(QUANTITIES), "since": now - timedelta(minutes=10)}).fetchall()
        for t in targets:
            rows = cur.execute(SERIES, t | {"since": now - HISTORY, "now": now}).fetchall()
            y = fill_gaps(rows, made_at)
            if y is None:
                continue
            for f in forecast_all(y, HORIZONS):
                written += conn.execute(INSERT, t | {
                    "made_at": made_at, "target_ts": made_at + timedelta(minutes=f.horizon), "horizon": f.horizon,
                    "method": f.method, "value": f.value, "lower": f.lower, "upper": f.upper}).rowcount
    conn.execute(SCORE, {"since": now - timedelta(hours=2), "now": now})
    return written
