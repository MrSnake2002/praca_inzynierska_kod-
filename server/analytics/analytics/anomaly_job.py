# ta sama metoda bez przerwy = jeden epizod (ts .. ts_end)
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from . import settings as sensor_settings
from .anomaly import Anomaly, Point, check_missing, detect

log = logging.getLogger(__name__)

HISTORY = timedelta(hours=2)        # zscore patrzy na ostatnią godzinę, stuck na 2 h
SKIP_QUANTITIES = ("battery", "link_quality")
RECOVERY_POINTS = 6                 # tyle normalnych odczytów z rzędu kończy powrót do normy

SCHEMA = """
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
"""

# po ts_db, nie ts: dane z bufora RPi przychodzą później
SERIES = """
SELECT device_id, quantity, min(location) AS location, min(ts) AS first_new_ts FROM measurements
WHERE ts_db > %(since)s AND kind = 'measurement' AND value_num IS NOT NULL
  AND adapter <> 'analytics' AND quantity <> ALL(%(skip)s)
GROUP BY device_id, quantity
"""

POINTS = """
SELECT ts, ts_db > %(since)s AS is_new, value_num, uncertainty FROM measurements
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND ts > %(from)s AND value_num IS NOT NULL
ORDER BY ts
"""

EPISODES = """
SELECT ts, coalesce(ts_end, ts) AS ts_end, method FROM anomalies
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND coalesce(ts_end, ts) >= %(since)s
  AND method IN ('range', 'spike', 'zscore', 'stuck')
"""

# ostatni pomiar + mediana odstępu z doby (cisza)
CADENCE = """
SELECT device_id, quantity, location, max(ts) AS last_ts,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY gap) AS median_gap_s, count(*) AS n
FROM (
    SELECT device_id, quantity, location, ts,
           extract(epoch FROM ts - lag(ts) OVER (PARTITION BY device_id, quantity ORDER BY ts)) AS gap
    FROM measurements
    WHERE ts > %(day)s AND kind = 'measurement' AND adapter <> 'analytics' AND quantity <> ALL(%(skip)s)
) t
GROUP BY device_id, quantity, location
"""

INSERT = """
INSERT INTO anomalies (ts, ts_end, location, device_id, quantity, value, method, score, threshold, detail)
VALUES (%(ts)s, %(ts)s, %(location)s, %(device_id)s, %(quantity)s, %(value)s, %(method)s, %(score)s, %(threshold)s,
        %(detail)s)
ON CONFLICT DO NOTHING
"""

# przedłużenie epizodu
EXTEND = """
UPDATE anomalies SET ts_end = %(ts)s,
       value = CASE WHEN %(score)s > score THEN %(value)s ELSE value END,
       detail = CASE WHEN %(score)s > score THEN %(detail)s ELSE detail END,
       score = greatest(score, %(score)s)
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND method = %(method)s AND ts = %(start)s
  AND coalesce(ts_end, ts) < %(ts)s
"""


@dataclass(frozen=True)
class Action:
    # nowy epizod (start == ts) albo przedłużenie od start
    row: dict
    anomaly: Anomaly
    start: datetime

    @property
    def is_new(self) -> bool:
        return self.start == self.row["ts"]


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA)


def scan_series(points: list[dict], episodes: list[dict], quantity: str) -> list[Action]:
    # baseline aktualizowany dopiero po RECOVERY_POINTS normalnych odczytach
    # metoda -> początek epizodu, w którym jest poprzedni punkt
    open_episodes: dict[str, datetime] = {}
    history: list[Point] = []
    baseline: float | None = None
    normal_streak = 0
    actions: list[Action] = []
    for row in points:
        p = Point(row["ts"], row["value_num"])
        if row["is_new"]:
            found = detect(quantity, p, history, sigma_floor=row["uncertainty"] or 0.0, baseline=baseline)
            current: dict[str, datetime] = {}
            for a in found:
                start = open_episodes.get(a.method, p.ts)
                current[a.method] = start
                actions.append(Action(row, a, start))
        else:
            current = {e["method"]: e["ts"] for e in episodes if e["ts"] <= p.ts <= e["ts_end"]}
        open_episodes = current
        normal_streak = 0 if current else normal_streak + 1
        if normal_streak >= RECOVERY_POINTS or baseline is None and not current:
            baseline = p.value
        history.append(p)
    return actions


def run_once(conn: psycopg.Connection, since: datetime, now: datetime,
             settings: sensor_settings.Settings = sensor_settings.DEFAULT) -> int:
    # zwraca liczbę nowych anomalii, pomija metody wyłączone w ustawieniach
    written = 0
    with conn.cursor(row_factory=dict_row) as cur:
        series = cur.execute(SERIES, {"since": since, "skip": list(SKIP_QUANTITIES)}).fetchall()
        for s in series:
            key = {"device_id": s["device_id"], "quantity": s["quantity"]}
            start = s["first_new_ts"] - HISTORY
            points = cur.execute(POINTS, key | {"since": since, "from": start}).fetchall()
            episodes = cur.execute(EPISODES, key | {"since": start}).fetchall()
            off = settings.anomaly_off(s["device_id"], s["quantity"])
            for act in scan_series(points, episodes, s["quantity"]):
                a = act.anomaly
                if a.method in off:
                    continue
                params = key | {"ts": act.row["ts"], "location": s["location"], "value": act.row["value_num"],
                                "method": a.method, "score": a.score, "threshold": a.threshold,
                                "detail": a.detail, "start": act.start}
                if act.is_new:
                    written += conn.execute(INSERT, params).rowcount
                else:
                    conn.execute(EXTEND, params)
        for c in cur.execute(CADENCE, {"day": now - timedelta(days=1), "skip": list(SKIP_QUANTITIES)}).fetchall():
            # cisza tylko dla czujników z >= 20 pomiarami/dobę, próg >= 5 odstępów
            if c["n"] < 20 or c["median_gap_s"] is None or "missing" in settings.anomaly_off(c["device_id"], c["quantity"]):
                continue
            a = check_missing(c["last_ts"], now, min_gap=timedelta(seconds=5 * c["median_gap_s"]))
            if a:
                written += conn.execute(INSERT, {"ts": c["last_ts"], "location": c["location"],
                                                 "device_id": c["device_id"], "quantity": c["quantity"],
                                                 "value": None, "method": a.method, "score": a.score,
                                                 "threshold": a.threshold, "detail": a.detail}).rowcount
    if written:
        log.info("Nowe anomalie: %d", written)
    return written
