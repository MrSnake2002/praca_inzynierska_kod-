# co minutę: anomalie, potem fuzja (fusion-<lokalizacja>); co 5 min prognozy
import json
import logging
import os
import signal
import threading
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row

from . import anomaly_filter, anomaly_job, consistency_job, control, forecast_job, kalman, ventilation
from . import settings as sensor_settings
from .fusion import Reading, consistent, fuse, fuse_unweighted
from .presence import Evidence, closed_since, light_switched, probability, sealed_room

log = logging.getLogger("analytics")

PERIOD_S = float(os.environ.get("ANALYTICS_PERIOD_S", "60"))
MAX_AGE = timedelta(minutes=float(os.environ.get("FUSION_MAX_AGE_MIN", "10")))   # starsze odczyty pomijamy
STATE_MAX_AGE = timedelta(minutes=15)    # stany Zigbee przychodzą co najmniej co 5 min (heartbeat)
EVENT_WINDOW = timedelta(minutes=float(os.environ.get("PRESENCE_EVENT_WINDOW_MIN", "2")))
# fuzja: wielkości z >= 2 urządzeń; temperatura i wilgotność zawsze (prognoza)
ALWAYS_FUSED = ("temperature", "humidity")
# parametry urządzeń, nie otoczenia
NOT_FUSED = frozenset(q.strip() for q in os.environ.get(
    "FUSION_EXCLUDE", "battery,link_quality,target_distance,co2_voltage").split(",") if q.strip())
LIGHT_LOOKBACK = timedelta(minutes=10)   # odczyt światła sprzed okna zdarzeń, do porównania
# musi objąć MAX_AGE i CO2_TREND_WINDOW
ANOMALY_LOOKBACK = timedelta(hours=1)
DRIFT_EVERY = timedelta(minutes=10)      # dryf (CUSUM na 48 h danych) liczony rzadziej
FORECAST_EVERY = timedelta(minutes=float(os.environ.get("FORECAST_EVERY_MIN", "5")))

LATEST = """
SELECT DISTINCT ON (device_id, quantity) device_id, quantity, kind, ts, value_num, value_bool,
       uncertainty, quality_status, unit
FROM measurements
WHERE location = %(location)s AND ts > %(since)s AND adapter <> 'analytics'
ORDER BY device_id, quantity, ts DESC
"""

# prawdziwe zmiany drzwi/okna (Zigbee powtarza stan co 5 min)
RECENT_EVENTS = """
SELECT device_id, quantity, ts FROM (
    SELECT device_id, quantity, ts, value_bool,
           lag(value_bool) OVER (PARTITION BY device_id, quantity ORDER BY ts) AS prev
    FROM measurements
    WHERE location = %(location)s AND ts > %(day)s AND quantity IN ('door_closed', 'contact_closed')
) t
WHERE ts > %(since)s AND prev IS NOT NULL AND prev <> value_bool
"""

# drzwi + wykrycia do logiki zamkniętego pokoju (okno się nie liczy)
DOORS = """
SELECT device_id, ts, value_bool FROM measurements
WHERE location = %(location)s AND quantity = 'door_closed' AND ts > %(day)s AND value_bool IS NOT NULL
ORDER BY device_id, ts
"""

DETECTIONS = """
SELECT device_id, quantity, ts FROM measurements
WHERE location = %(location)s AND quantity IN ('presence', 'occupancy') AND value_bool
  AND adapter <> 'analytics' AND ts > %(day)s
"""

# z zapasem, żeby mieć odczyt sprzed skoku
LIGHT = """
SELECT device_id, ts, value_num FROM measurements
WHERE location = %(location)s AND quantity = 'illuminance' AND value_num IS NOT NULL
  AND quality_status <> 'bad' AND adapter <> 'analytics' AND ts > %(since)s AND ts <= %(now)s
ORDER BY device_id, ts
"""

# wietrzenie: okno, CO2, poprzedni poziom
WINDOWS = """
SELECT device_id, ts, value_bool FROM measurements
WHERE location = %(location)s AND quantity = 'contact_closed' AND ts > %(day)s AND value_bool IS NOT NULL
  AND adapter <> 'analytics'
ORDER BY device_id, ts
"""
CO2_HISTORY = """
SELECT device_id, ts, value_num FROM measurements
WHERE location = %(location)s AND quantity = 'co2' AND kind = 'measurement' AND value_num IS NOT NULL
  AND quality_status <> 'bad' AND adapter <> 'analytics' AND ts > %(since)s AND ts <= %(now)s
ORDER BY ts
"""
PREVIOUS_VENTILATION = """
SELECT raw FROM measurements
WHERE device_id = %(device)s AND quantity = 'ventilation_state' AND ts < %(tick)s AND ts > %(since)s
ORDER BY ts DESC LIMIT 1
"""
CO2_TREND_WINDOW = timedelta(minutes=15)

LOCATIONS = """SELECT DISTINCT location FROM measurements WHERE ts > now() - interval '1 hour' AND adapter <> 'analytics'"""

INSERT = """
INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind, value_num,
    value_bool, unit, seq, quality_status, quality_flags, uncertainty, adapter, protocol, raw)
VALUES (%(ts)s, %(ts)s, %(location)s, %(device_id)s, %(sensor_type)s, %(quantity)s, %(kind)s, %(value_num)s,
    %(value_bool)s, %(unit)s, %(seq)s, %(status)s, %(flags)s, %(uncertainty)s, 'analytics', 'internal', %(raw)s)
ON CONFLICT DO NOTHING
"""

# stan Kalmana (przeżywa restart)
KALMAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS fusion_state (
    location        text             NOT NULL,
    quantity        text             NOT NULL,
    x               double precision NOT NULL,
    p               double precision NOT NULL,
    ts              timestamptz      NOT NULL,
    rejected_streak integer          NOT NULL DEFAULT 0,
    PRIMARY KEY (location, quantity)
);
"""
KALMAN_LOAD = "SELECT x, p, ts, rejected_streak FROM fusion_state WHERE location = %(location)s AND quantity = %(quantity)s"
KALMAN_SAVE = """
INSERT INTO fusion_state (location, quantity, x, p, ts, rejected_streak)
VALUES (%(location)s, %(quantity)s, %(x)s, %(p)s, %(ts)s, %(streak)s)
ON CONFLICT (location, quantity) DO UPDATE SET x = EXCLUDED.x, p = EXCLUDED.p, ts = EXCLUDED.ts,
    rejected_streak = EXCLUDED.rejected_streak
"""
# wszystkie odczyty, nie tylko najnowszy
KALMAN_READINGS = """
SELECT ts, device_id, value_num, uncertainty, unit FROM measurements
WHERE location = %(location)s AND quantity = %(quantity)s AND ts > %(since)s AND ts <= %(now)s
  AND kind = 'measurement' AND value_num IS NOT NULL AND quality_status <> 'bad' AND adapter <> 'analytics'
ORDER BY ts
"""


def fusable_quantities(rows: list[dict], now: datetime) -> list[str]:
    devices: dict[str, set[str]] = {}
    for r in rows:
        if (r["kind"] == "measurement" and r["value_num"] is not None and r["quantity"] not in NOT_FUSED
                and r["quality_status"] != "bad" and now - r["ts"] <= MAX_AGE):
            devices.setdefault(r["quantity"], set()).add(r["device_id"])
    return sorted(q for q, d in devices.items() if len(d) >= 2 or q in ALWAYS_FUSED)


def fuse_quantity(rows: list[dict], quantity: str, now: datetime) -> dict | None:
    fresh = [r for r in rows
             if r["quantity"] == quantity and r["kind"] == "measurement" and r["value_num"] is not None
             and r["quality_status"] != "bad" and now - r["ts"] <= MAX_AGE]
    if not fresh:
        return None
    # tylko najczęstsza jednostka
    units = [r["unit"] for r in fresh]
    unit = max(set(units), key=units.count)
    fresh = [r for r in fresh if r["unit"] == unit]
    flags: list[str] = []
    known = [r["uncertainty"] for r in fresh if r["uncertainty"]]
    if known:
        # bez sigma: największa z pozostałych
        fallback = max(known)
        readings = [Reading(r["device_id"], r["value_num"], r["uncertainty"] or fallback) for r in fresh]
        flags += [f"assumed_sigma:{r['device_id']}" for r in fresh if not r["uncertainty"]]
        result = fuse(readings)
    else:
        # nikt nie podaje sigma: zwykła średnia
        result = fuse_unweighted([Reading(r["device_id"], r["value_num"], 0.0) for r in fresh])
        flags.append("no_uncertainty")
    if result is None:
        return None
    flags += [f"rejected:{r.device_id}" for r in result.rejected]
    if len(result.used) == 2 and known and not consistent(*result.used):
        flags.append("inconsistent")
    if len(result.used) == 1:
        flags.append("single_source")
    benign = {"single_source", "no_uncertainty"}
    sigma = None if result.sigma is None else round(result.sigma, 3)
    return {"quantity": quantity, "kind": "measurement", "value_num": round(result.value, 3), "value_bool": None,
            "unit": unit, "uncertainty": sigma, "flags": flags,
            "status": "suspect" if any(f not in benign and not f.startswith("assumed_sigma:") for f in flags)
            else "good",
            "raw": json.dumps({"used": {r.device_id: r.value for r in result.used},
                               "rejected": {r.device_id: r.value for r in result.rejected}})}


def kalman_quantity(conn: psycopg.Connection, location: str, quantity: str, unit: str | None,
                    allowed: set[str], now: datetime,
                    flagged: anomaly_filter.Flagged | None = None) -> dict | None:
    # None, gdy brak sigma; flagged pomijane
    key = {"location": location, "quantity": quantity}
    with conn.cursor(row_factory=dict_row) as cur:
        rows = [r for r in cur.execute(KALMAN_READINGS, key | {"since": now - MAX_AGE, "now": now}).fetchall()
                if r["device_id"] in allowed and r["unit"] == unit]
        saved = cur.execute(KALMAN_LOAD, key).fetchone()
    dropped: list[dict] = []
    if flagged is not None:
        rows, dropped = flagged.split(rows, quantity)
    known = [r["uncertainty"] for r in rows if r["uncertainty"]]
    if not rows or not known:
        return None
    fallback = max(known)
    state = None
    # stan starszy niż MAX_AGE: od nowa
    if saved and now - saved["ts"] <= MAX_AGE:
        state = kalman.State(saved["x"], saved["p"], saved["ts"], saved["rejected_streak"])
    result = kalman.run(state, [(r["ts"], r["device_id"], r["value_num"], r["uncertainty"] or fallback)
                                for r in rows], quantity)
    if result is None:
        return None
    s = result.state
    conn.execute(KALMAN_SAVE, key | {"x": s.x, "p": s.p, "ts": s.t, "streak": s.rejected_streak})
    out = kalman.predict(s, now, kalman.process_noise(quantity, s.x))
    devices = sorted({r["device_id"] for r in rows})
    rejected = {st.device_id: st.z for st in result.steps if not st.accepted}
    flags = [f"rejected:{d}" for d in sorted(rejected)]
    flags += [f"assumed_sigma:{d}" for d in sorted({r["device_id"] for r in rows if not r["uncertainty"]})]
    if len(devices) == 1:
        flags.append("single_source")
    if result.resets:
        flags.append("kalman_reset")
    flags += anomaly_filter.flags(dropped)
    accepted = [st for st in result.steps if st.accepted]
    return {"quantity": quantity, "kind": "measurement", "value_num": round(out.x, 3), "value_bool": None,
            "unit": unit, "uncertainty": round(out.p ** 0.5, 3), "flags": flags,
            "status": "suspect" if rejected or result.resets else "good",
            "raw": json.dumps({"method": "kalman", "readings": len(result.steps), "accepted": len(accepted),
                               "used": sorted({st.device_id for st in accepted}), "rejected": rejected,
                               "anomaly_filtered": len(dropped),
                               "max_nis": round(max((st.nis for st in result.steps), default=0.0), 2)})}


def presence_evidence(rows: list[dict], events: list[dict], now: datetime) -> list[Evidence]:
    evidence = [Evidence(r["device_id"], r["quantity"], bool(r["value_bool"]))
                for r in rows
                if r["quantity"] in ("presence", "occupancy") and r["value_bool"] is not None
                and now - r["ts"] <= STATE_MAX_AGE]
    for device in sorted({e["device_id"] for e in events if e["quantity"] in ("door_closed", "contact_closed")}):
        evidence.append(Evidence(device, "door_change", True))
    return evidence


def sealed_evidence(doors: list[dict], detections: list[datetime], now: datetime) -> list[Evidence]:
    by_door: dict[str, list[tuple[datetime, bool]]] = {}
    for d in doors:
        by_door.setdefault(d["device_id"], []).append((d["ts"], d["value_bool"]))
    found = [sealed_room(device, rows, detections, now) for device, rows in sorted(by_door.items())]
    return [e for e in found if e]


def light_evidence(light: list[dict], now: datetime) -> list[Evidence]:
    by_device: dict[str, list[tuple[datetime, float]]] = {}
    for r in light:
        by_device.setdefault(r["device_id"], []).append((r["ts"], r["value_num"]))
    return [Evidence(device, "light_change", True) for device, rows in sorted(by_device.items())
            if light_switched(rows, now - EVENT_WINDOW)]


def fuse_presence(rows: list[dict], events: list[dict], now: datetime,
                  doors: list[dict] = (), detections: list[datetime] = (), light: list[dict] = ()) -> list[dict]:
    evidence = presence_evidence(rows, events, now)
    if evidence:
        # samo światło nie daje wyniku
        evidence += light_evidence(list(light), now)
        evidence += sealed_evidence(list(doors), list(detections), now)
    if not evidence:
        return []
    p, contributions = probability(evidence)
    raw = json.dumps(contributions)
    return [
        {"quantity": "presence_probability", "kind": "measurement", "value_num": round(100 * p, 1),
         "value_bool": None, "unit": "%", "uncertainty": None, "flags": [], "status": "good", "raw": raw},
        {"quantity": "presence", "kind": "state", "value_num": None, "value_bool": p >= 0.5, "unit": None,
         "uncertainty": None, "flags": [], "status": "good", "raw": raw},
    ]


def ventilation_inputs(rows: list[dict], fused: list[dict], presence: list[dict], windows: list[dict],
                       co2_history: list[dict], now: datetime) -> ventilation.Inputs:
    # wynik fuzji albo średnia aktualnych odczytów
    values: dict[str, float] = {}
    sigmas: dict[str, float] = {}
    by_quantity = {r["quantity"]: r for r in fused}
    for q in ventilation.THRESHOLDS:
        if q in by_quantity and by_quantity[q]["value_num"] is not None:
            values[q] = by_quantity[q]["value_num"]
            if by_quantity[q]["uncertainty"]:
                sigmas[q] = by_quantity[q]["uncertainty"]
            continue
        fresh = [r for r in rows if r["quantity"] == q and r["kind"] == "measurement" and r["value_num"] is not None
                 and r["quality_status"] != "bad" and now - r["ts"] <= MAX_AGE]
        if fresh:
            values[q] = sum(r["value_num"] for r in fresh) / len(fresh)
            u = [r["uncertainty"] for r in fresh if r["uncertainty"]]
            if u:
                sigmas[q] = max(u)
    window_open = open_since = None
    by_window: dict[str, list[tuple[datetime, bool]]] = {}
    for w in windows:
        by_window.setdefault(w["device_id"], []).append((w["ts"], not w["value_bool"]))   # True = otwarte
    current = {d: h for d, h in by_window.items() if h and now - h[-1][0] <= STATE_MAX_AGE}
    if current:
        opened = [closed_since(h) for h in current.values()]   # chwila otwarcia, jeśli teraz otwarte
        window_open = any(o is not None for o in opened)
        open_since = min((o for o in opened if o is not None), default=None)
    p = next((r["value_num"] / 100 for r in presence if r["quantity"] == "presence_probability"), None)
    history = [(r["ts"], r["value_num"]) for r in co2_history]
    return ventilation.Inputs(values, sigmas, window_open, open_since, p, history)


def previous_level(raw: str | None) -> int | None:
    try:
        lvl = json.loads(raw).get("level") if raw else None
    except (ValueError, AttributeError):
        return None
    return lvl if isinstance(lvl, int) else None


def fuse_ventilation(inp: ventilation.Inputs, now: datetime, previous_level: int | None) -> list[dict]:
    res = ventilation.evaluate(inp, now, previous_level)
    if res is None:
        return []
    raw = json.dumps(res.raw)
    out = [
        {"quantity": "ventilation_need", "kind": "measurement", "value_num": round(100 * res.need, 1),
         "value_bool": None, "unit": "%", "flags": res.flags, "status": "good", "raw": raw,
         "uncertainty": None if res.uncertainty is None else round(100 * res.uncertainty, 1)},
        {"quantity": "ventilation_state", "kind": "state", "value_num": res.state, "value_bool": None,
         "unit": None, "uncertainty": None, "flags": res.flags, "status": "good", "raw": raw},
    ]
    if res.minutes is not None:
        out.append({"quantity": "co2_minutes_to_limit", "kind": "measurement", "value_num": round(res.minutes, 1),
                    "value_bool": None, "unit": "min", "uncertainty": None, "flags": [], "status": "good", "raw": raw})
    return out


def ensure_schema(conn: psycopg.Connection) -> None:
    sensor_settings.ensure_schema(conn)
    conn.execute(KALMAN_SCHEMA)
    control.ensure_schema(conn)


# wejścia reguł spoza fuzji
# bieżące anomalie: epizod trwał niedawno albo świeże missing
ACTIVE_ANOMALIES = """
SELECT DISTINCT quantity FROM anomalies
WHERE location = %(location)s
  AND (coalesce(ts_end, ts) >= %(since)s OR (method = 'missing' AND detected_at >= %(since)s))
"""
ANOMALY_ACTIVE_FOR = timedelta(minutes=5)
# zalecenia przy zmianie + co 30 min
# jednorazowe (wyłącz światło) tylko przy zmianie
ADVICE_REFRESH = timedelta(minutes=30)
ADVICE_ONCE = frozenset({"advice_lights"})
LAST_ADVICE = """
SELECT DISTINCT ON (quantity) quantity, value_bool, ts FROM measurements
WHERE device_id = %(device)s AND ts > %(since)s
ORDER BY quantity, ts DESC
"""
FUSED_AT = """
SELECT value_num FROM measurements
WHERE device_id = %(device)s AND quantity = %(quantity)s AND ts <= %(ts)s AND ts > %(ts)s - interval '10 minutes'
ORDER BY ts DESC LIMIT 1
"""
LAST_PRESENCE = """
SELECT max(ts) FROM measurements
WHERE device_id = %(device)s AND quantity = 'presence' AND value_bool AND ts > %(since)s
"""


def control_inputs(conn, location: str, rows: list[dict], fused: list[dict], vent: list[dict],
                   inp: ventilation.Inputs, now: datetime) -> control.Inputs:
    by_q = {r["quantity"]: r for r in fused + vent}
    rain = [r["value_bool"] for r in rows if r["quantity"] == "rain" and r["value_bool"] is not None
            and now - r["ts"] <= STATE_MAX_AGE]
    device = f"fusion-{location}"
    t_open = None
    if inp.window_open and inp.open_since:
        row = conn.execute(FUSED_AT, {"device": device, "quantity": "temperature", "ts": inp.open_since}).fetchone()
        t_open = row[0] if row else None
    last = conn.execute(LAST_PRESENCE, {"device": device, "since": now - timedelta(days=1)}).fetchone()[0]
    anomalies = frozenset(q for (q,) in conn.execute(ACTIVE_ANOMALIES, {"location": location,
                                                                        "since": now - ANOMALY_ACTIVE_FOR}))
    return control.Inputs(
        co2=inp.values.get("co2"),
        minutes_to_limit=by_q["co2_minutes_to_limit"]["value_num"] if "co2_minutes_to_limit" in by_q else None,
        presence=inp.presence,
        window_open=inp.window_open,
        rain=any(rain) if rain else None,
        temperature=by_q["temperature"]["value_num"] if "temperature" in by_q else None,
        temperature_at_open=t_open,
        last_presence=last,
        anomalies=anomalies,
    )


def advice_changed(conn, location: str, advices: list[dict], now: datetime) -> list[dict]:
    last = {q: (v, ts) for q, v, ts in conn.execute(
        LAST_ADVICE, {"device": f"sterowanie-{location}", "since": now - timedelta(days=1)}).fetchall()}

    def needed(a: dict) -> bool:
        if a["advice"] not in last or last[a["advice"]][0] != a["on"]:
            return True
        return a["advice"] not in ADVICE_ONCE and now - last[a["advice"]][1] >= ADVICE_REFRESH

    return [a for a in advices if "advice" in a and needed(a)]


def advice_rows(location: str, advices: list[dict]) -> list[tuple[str, str, dict]]:
    # jako stany sterowanie-<lokalizacja>
    return [(f"sterowanie-{location}", "control", {
        "quantity": a["advice"], "kind": "state", "value_num": None, "value_bool": a["on"], "unit": None,
        "uncertainty": None, "flags": [], "status": "good", "raw": json.dumps({"reason": a["reason"]},
                                                                                ensure_ascii=False)})
        for a in advices if "advice" in a]


def run_once(conn: psycopg.Connection, now: datetime | None = None,
             settings: sensor_settings.Settings | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    tick = now.replace(second=0, microsecond=0)
    settings = settings or sensor_settings.load(conn)
    written = 0
    for (location,) in conn.execute(LOCATIONS).fetchall():
        with conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(LATEST, {"location": location, "since": now - timedelta(days=1)}).fetchall()
            day = now - timedelta(days=1)
            events = cur.execute(RECENT_EVENTS, {"location": location, "since": now - EVENT_WINDOW,
                                                 "day": day}).fetchall()
            doors = cur.execute(DOORS, {"location": location, "day": day}).fetchall()
            detections = cur.execute(DETECTIONS, {"location": location, "day": day}).fetchall()
            light = cur.execute(LIGHT, {"location": location, "since": now - EVENT_WINDOW - LIGHT_LOOKBACK,
                                        "now": now}).fetchall()
            windows = cur.execute(WINDOWS, {"location": location, "day": day}).fetchall()
            co2_history = cur.execute(CO2_HISTORY, {"location": location, "since": now - CO2_TREND_WINDOW,
                                                    "now": now}).fetchall()
            prev = cur.execute(PREVIOUS_VENTILATION, {"device": f"fusion-{location}", "tick": tick,
                                                      "since": tick - timedelta(minutes=10)}).fetchone()
        # wyłączone z fuzji w ustawieniach
        rows = [r for r in rows if settings.in_fusion(r["device_id"], r["quantity"])]
        events = [e for e in events if settings.in_fusion(e["device_id"], e["quantity"])]
        doors = [d for d in doors if settings.in_fusion(d["device_id"], "door_closed")]
        detections = [d["ts"] for d in detections if settings.in_fusion(d["device_id"], d["quantity"])]
        light = [r for r in light if settings.in_fusion(r["device_id"], "illuminance")]
        windows = [w for w in windows if settings.in_fusion(w["device_id"], "contact_closed")]
        co2_history = [r for r in co2_history if settings.in_fusion(r["device_id"], "co2")]
        # filtr anomalii
        flagged = anomaly_filter.load(conn, location, now - ANOMALY_LOOKBACK)
        rows, dropped = flagged.split(rows)
        light, _ = flagged.split(light, "illuminance")
        co2_history, _ = flagged.split(co2_history, "co2")
        results: list[tuple[str, str, dict]] = []   # (urządzenie, typ, wynik)
        for q in fusable_quantities(rows, now):
            baseline = fuse_quantity(rows, q, now)
            if baseline is None:
                continue
            baseline["flags"] = baseline["flags"] + anomaly_filter.flags(
                [r for r in dropped if r["quantity"] == q and now - r["ts"] <= MAX_AGE])
            # Kalman sam pomija epizody, więc bierzemy też odrzucone czujniki
            allowed = {r["device_id"] for r in rows + dropped if r["quantity"] == q}
            k = kalman_quantity(conn, location, q, baseline["unit"], allowed, now, flagged)
            if k is None:
                results.append((f"fusion-{location}", "fusion", baseline))
            else:
                # Kalman = wynik, średnia ważona do porównania (T7)
                results.append((f"fusion-{location}", "fusion", k))
                results.append((f"srednia-{location}", "fusion_baseline", baseline))
        presence = fuse_presence(rows, events, now, doors, detections, light)
        results += [(f"fusion-{location}", "fusion", r) for r in presence]
        # korzysta z wyników powyżej
        fused = [r for d, t, r in results if t == "fusion"]
        inp = ventilation_inputs(rows, fused, presence, windows, co2_history, now)
        previous = previous_level(prev["raw"] if prev else None)
        vent = fuse_ventilation(inp, now, previous)
        results += [(f"fusion-{location}", "fusion", r) for r in vent]
        for device_id, sensor_type, r in results:
            params = r | {"ts": tick, "location": location, "device_id": device_id, "sensor_type": sensor_type,
                          "seq": int(tick.timestamp() // 60)}
            written += conn.execute(INSERT, params).rowcount
        # błąd sterowania nie zatrzymuje fuzji
        try:
            decided = control.run(conn, location, control_inputs(conn, location, rows, fused, vent, inp, now), now)
            for device_id, sensor_type, r in advice_rows(location, advice_changed(conn, location, decided, now)):
                conn.execute(INSERT, r | {"ts": tick, "location": location, "device_id": device_id,
                                          "sensor_type": sensor_type, "seq": int(tick.timestamp() // 60)})
            for c in decided:
                if "actuator" in c:
                    log.info("%s: %s -> %s (%s, %s%s)", location, c["actuator"], c["action"], c["rule"],
                             c["reason"], ", cień" if c["status"] == "shadow" else "")
        except psycopg.Error:
            log.exception("Błąd reguł sterowania dla %s", location)
    return written


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    dsn = os.environ["DATABASE_URL"]
    conn = None
    # po starcie ostatnie 10 min, UNIQUE chroni przed duplikatami
    checked_until = datetime.now(timezone.utc) - timedelta(minutes=10)
    last_forecast: datetime | None = None
    last_drift: datetime | None = None
    while not stop.is_set():
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(dsn, autocommit=True)
                anomaly_job.ensure_schema(conn)
                ensure_schema(conn)
                forecast_job.ensure_schema(conn)
                log.info("Połączono z bazą, okres %.0f s", PERIOD_S)
            now = datetime.now(timezone.utc)
            settings = sensor_settings.load(conn)
            # najpierw anomalie, potem fuzja
            # zakładka 2 min na opóźnienia MQTT
            anomaly_job.run_once(conn, checked_until - timedelta(minutes=2), now, settings)
            checked_until = now
            with_drift = last_drift is None or now - last_drift >= DRIFT_EVERY
            consistency_job.run_once(conn, now, settings, with_drift)
            if with_drift:
                last_drift = now
            n = run_once(conn, now, settings)
            log.debug("Zapisano %d wyników fuzji", n)
            if last_forecast is None or now - last_forecast >= FORECAST_EVERY:
                forecast_job.run_once(conn, now)
                last_forecast = now
        except psycopg.OperationalError as e:
            log.warning("Baza niedostępna: %s", e)
            conn = None
        except Exception:
            log.exception("Błąd w cyklu analityki")
        stop.wait(PERIOD_S)


if __name__ == "__main__":
    main()
