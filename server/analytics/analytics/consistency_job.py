# epizod od chwili podanej przez regułę, żeby filtr pomijał całość
import logging
from collections import defaultdict
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from . import consistency as c
from . import settings as sensor_settings
from .anomaly import Anomaly

log = logging.getLogger(__name__)

EPISODE_GAP = timedelta(minutes=20)   # epizod bez potwierdzenia dłużej niż tyle uznajemy za zamknięty

LOCATIONS = """SELECT DISTINCT location FROM measurements WHERE ts > %(since)s AND adapter <> 'analytics'"""

# date_bin działa też bez TimescaleDB
DRIFT_SERIES = """
SELECT device_id, date_bin('10 minutes', ts, TIMESTAMPTZ '2000-01-01') AS t, avg(value_num) AS v
FROM measurements
WHERE location = %(location)s AND quantity = %(quantity)s AND kind = 'measurement' AND value_num IS NOT NULL
  AND quality_status <> 'bad' AND ts > %(since)s AND ts <= %(now)s
  AND (adapter <> 'analytics' OR device_id = %(fusion)s)
GROUP BY 1, 2
"""

DEVICE_HEALTH = """
SELECT DISTINCT ON (device_id, quantity) device_id, quantity, location, ts, value_num FROM measurements
WHERE quantity IN ('battery', 'link_quality') AND value_num IS NOT NULL AND adapter <> 'analytics'
  AND ts > %(since)s
ORDER BY device_id, quantity, ts DESC
"""

STATES = """
SELECT device_id, quantity, ts, value_bool, adapter FROM measurements
WHERE location = %(location)s AND value_bool IS NOT NULL AND ts > %(since)s AND ts <= %(now)s
  AND quantity IN ('presence', 'occupancy', 'door_closed', 'contact_closed')
ORDER BY ts
"""

CO2 = """
SELECT device_id, ts, value_num FROM measurements
WHERE location = %(location)s AND quantity = 'co2' AND kind = 'measurement' AND value_num IS NOT NULL
  AND quality_status <> 'bad' AND adapter <> 'analytics' AND ts > %(since)s AND ts <= %(now)s
ORDER BY ts
"""

OPEN_EPISODE = """
SELECT ts FROM anomalies
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND method = %(method)s
  AND coalesce(ts_end, ts) >= %(recent)s
ORDER BY ts DESC LIMIT 1
"""

EXTEND = """
UPDATE anomalies SET ts_end = %(now)s, score = greatest(score, %(score)s), detail = %(detail)s,
       value = coalesce(%(value)s, value)
WHERE device_id = %(device_id)s AND quantity = %(quantity)s AND method = %(method)s AND ts = %(start)s
"""

INSERT = """
INSERT INTO anomalies (ts, ts_end, location, device_id, quantity, value, method, score, threshold, detail)
VALUES (%(start)s, %(now)s, %(location)s, %(device_id)s, %(quantity)s, %(value)s, %(method)s, %(score)s,
        %(threshold)s, %(detail)s)
ON CONFLICT DO NOTHING
"""


def record(conn, location: str, device_id: str, quantity: str, a: Anomaly, start: datetime, now: datetime,
           value: float | None, settings: sensor_settings.Settings) -> int:
    # 1 = nowy epizod
    if a.method in settings.anomaly_off(device_id, quantity):
        return 0
    key = {"device_id": device_id, "quantity": quantity, "method": a.method}
    params = key | {"location": location, "now": now, "score": a.score, "threshold": a.threshold,
                    "detail": a.detail, "value": value}
    row = conn.execute(OPEN_EPISODE, key | {"recent": now - EPISODE_GAP}).fetchone()
    if row:
        conn.execute(EXTEND, params | {"start": row[0]})
        return 0
    return conn.execute(INSERT, params | {"start": min(start, now)}).rowcount


def drift(conn, location: str, now: datetime, settings: sensor_settings.Settings) -> int:
    written = 0
    fusion_id = f"fusion-{location}"
    since = now - c.DRIFT_WINDOW - c.DRIFT_REFERENCE
    with conn.cursor(row_factory=dict_row) as cur:
        for q in c.DRIFT_QUANTITIES:
            series: dict[str, dict[datetime, float]] = defaultdict(dict)
            for r in cur.execute(DRIFT_SERIES, {"location": location, "quantity": q, "since": since, "now": now,
                                                "fusion": fusion_id}).fetchall():
                series[r["device_id"]][r["t"]] = r["v"]
            fusion = series.pop(fusion_id, {})
            for device_id, values in sorted(series.items()):
                found = c.check_drift(q, values, fusion, now)
                if found:
                    written += record(conn, location, device_id, q, found.anomaly, found.start, now, found.value,
                                      settings)
    return written


def device_health(conn, now: datetime, settings: sensor_settings.Settings) -> int:
    written = 0
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(DEVICE_HEALTH, {"since": now - timedelta(days=1)}).fetchall()
    for r in rows:
        check = c.check_battery if r["quantity"] == "battery" else c.check_link
        a = check(r["value_num"])
        if a:
            written += record(conn, r["location"], r["device_id"], r["quantity"], a, r["ts"], now, r["value_num"],
                              settings)
    return written


def room_rules(conn, location: str, now: datetime, settings: sensor_settings.Settings) -> int:
    written = 0
    with conn.cursor(row_factory=dict_row) as cur:
        states = cur.execute(STATES, {"location": location, "since": now - timedelta(days=1), "now": now}).fetchall()
        co2 = cur.execute(CO2, {"location": location, "since": now - c.CO2_EMPTY_WINDOW, "now": now}).fetchall()
    by_device: dict[tuple[str, str], list[tuple[datetime, bool]]] = defaultdict(list)
    for s in states:
        if s["adapter"] != "analytics" or s["device_id"] == f"fusion-{location}":
            by_device[(s["device_id"], s["quantity"])].append((s["ts"], s["value_bool"]))
    pir = [t for (d, q), rows in by_device.items() if q == "occupancy" for t, v in rows if v]
    radars = {d: rows for (d, q), rows in by_device.items() if q == "presence" and d != f"fusion-{location}"}
    for device_id, rows in sorted(radars.items()):
        for found in (c.check_pir_radar(pir, rows, now), c.check_presence_stuck(rows, now)):
            if found:
                written += record(conn, location, device_id, "presence", found.anomaly, found.start, now, None,
                                  settings)
    presence = by_device.get((f"fusion-{location}", "presence"), [])
    openings = {d: rows for (d, q), rows in by_device.items() if q in ("door_closed", "contact_closed")}
    co2_by_device: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for r in co2:
        co2_by_device[r["device_id"]].append((r["ts"], r["value_num"]))
    for device_id, points in sorted(co2_by_device.items()):
        found = c.check_co2_empty_room(points, presence, openings, now)
        if found:
            written += record(conn, location, device_id, "co2", found.anomaly, found.start, now, found.value,
                              settings)
    return written


def run_once(conn: psycopg.Connection, now: datetime,
             settings: sensor_settings.Settings = sensor_settings.DEFAULT, with_drift: bool = True) -> int:
    # dryf drogi (48 h), stąd with_drift
    written = device_health(conn, now, settings)
    for (location,) in conn.execute(LOCATIONS, {"since": now - timedelta(hours=1)}).fetchall():
        written += room_rules(conn, location, now, settings)
        if with_drift:
            written += drift(conn, location, now, settings)
    if written:
        log.info("Nowe anomalie (reguły złożone): %d", written)
    return written
