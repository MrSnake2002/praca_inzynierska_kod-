import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
from psycopg.errors import UndefinedTable
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import queries as q

pool: ConnectionPool | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = ConnectionPool(os.environ["DATABASE_URL"], min_size=1, max_size=5,
                          kwargs={"row_factory": dict_row, "autocommit": True}, open=True)
    with pool.connection() as conn:
        conn.execute(q.SETTINGS_SCHEMA)
        conn.execute(q.CONTROL_SCHEMA)
    yield
    pool.close()


app = FastAPI(title="IoT API", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
                   allow_methods=["GET", "PUT", "POST"], allow_headers=["*"])


def fetch(sql: str, params: dict | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(sql, params or {}).fetchall()


def value_of(row: dict):
    # liczba, bool albo tekst
    for col in ("value_num", "value_bool", "value_text"):
        if row.get(col) is not None:
            return row[col]
    return None


def time_range(start: datetime | None, end: datetime | None, default: timedelta) -> tuple[datetime, datetime]:
    end = end or datetime.now(timezone.utc)
    start = start or end - default
    if start >= end:
        raise HTTPException(422, "start musi być wcześniejszy niż end")
    return start, end


Window = Annotated[int, Query(ge=1, le=24 * 365, description="Ile godzin wstecz szukać")]


@app.get("/health")
def health():
    fetch("SELECT 1")
    return {"status": "ok"}


@app.get("/api/devices")
def devices(window_h: Window = 24 * 7):
    out: dict[str, dict] = {}
    for r in fetch(q.DEVICES, {"window": f"{window_h} hours"}):
        d = out.setdefault(r["device_id"], {"device_id": r["device_id"], "sensor_type": r["sensor_type"],
                                            "location": r["location"], "quantities": []})
        d["quantities"].append({"quantity": r["quantity"], "kind": r["kind"], "unit": r["unit"],
                                "last_ts": r["last_ts"]})
    return list(out.values())


@app.get("/api/latest")
def latest(location: str | None = None, device_id: str | None = None, window_h: Window = 24):
    rows = fetch(q.LATEST, {"window": f"{window_h} hours", "location": location, "device_id": device_id})
    return [{"device_id": r["device_id"], "sensor_type": r["sensor_type"], "location": r["location"],
             "quantity": r["quantity"], "kind": r["kind"], "value": value_of(r), "unit": r["unit"],
             "ts": r["ts"], "quality": {"status": r["quality_status"], "flags": r["quality_flags"],
                                        "uncertainty": r["uncertainty"]}}
            for r in rows]


@app.get("/api/series")
def series(device_id: str, quantity: str, start: datetime | None = None, end: datetime | None = None,
           bucket: Literal["raw", "1m", "5m", "15m", "1h", "1d"] = "raw",
           limit: Annotated[int, Query(ge=1, le=100_000)] = 10_000):
    # bucket=raw: surowe punkty, inaczej avg/min/max/n
    start, end = time_range(start, end, timedelta(hours=24))
    params = {"device_id": device_id, "quantity": quantity, "start": start, "end": end, "limit": limit}
    if bucket == "raw":
        points = [{"ts": r["ts"], "value": value_of(r), "quality": r["quality_status"],
                   "flags": r["quality_flags"], "uncertainty": r["uncertainty"]}
                  for r in fetch(q.SERIES_RAW, params)]
    else:
        points = fetch(q.SERIES_BUCKET, params | {"bucket": q.BUCKETS[bucket]})
    return {"device_id": device_id, "quantity": quantity, "bucket": bucket, "start": start, "end": end,
            "points": points}


@app.get("/api/events")
def events(device_id: str | None = None, start: datetime | None = None, end: datetime | None = None,
           limit: Annotated[int, Query(ge=1, le=10_000)] = 500):
    start, end = time_range(start, end, timedelta(hours=24))
    rows = fetch(q.EVENTS, {"device_id": device_id, "start": start, "end": end, "limit": limit})
    return [{"ts": r["ts"], "device_id": r["device_id"], "quantity": r["quantity"], "kind": r["kind"],
             "value": value_of(r)} for r in rows]


@app.get("/api/adapters")
def adapters():
    return fetch(q.ADAPTERS)


@app.get("/api/rejected")
def rejected(limit: Annotated[int, Query(ge=1, le=1000)] = 50):
    return fetch(q.REJECTED, {"limit": limit})


@app.get("/api/anomalies")
def anomalies(device_id: str | None = None, quantity: str | None = None, start: datetime | None = None,
              end: datetime | None = None, limit: Annotated[int, Query(ge=1, le=10_000)] = 500):
    start, end = time_range(start, end, timedelta(hours=24))
    try:
        return fetch(q.ANOMALIES, {"device_id": device_id, "quantity": quantity, "start": start, "end": end,
                                   "limit": limit})
    except UndefinedTable:
        return []  # usługa analytics jeszcze nie utworzyła tabeli


@app.get("/api/predictions")
def predictions(device_id: str, quantity: str):
    # naive/linear/holt, 15/30/60 min, przedział ~95%
    try:
        return fetch(q.PREDICTIONS_LATEST, {"device_id": device_id, "quantity": quantity})
    except UndefinedTable:
        return []


@app.get("/api/predictions/accuracy")
def prediction_accuracy(device_id: str, quantity: str, days: Annotated[int, Query(ge=1, le=365)] = 7):
    # MAE, RMSE, bias, pokrycie
    try:
        return fetch(q.PREDICTION_ACCURACY, {"device_id": device_id, "quantity": quantity,
                                             "start": datetime.now(timezone.utc) - timedelta(days=days)})
    except UndefinedTable:
        return []


ANOMALY_METHODS = {"range", "spike", "zscore", "stuck", "missing", "drift", "consistency", "battery", "link"}


class SensorSettings(BaseModel):
    in_fusion: bool = True
    anomaly_off: list[str] = []


@app.get("/api/settings")
def get_settings():
    # tylko różne od domyślnych
    return fetch(q.SETTINGS)


@app.put("/api/settings/{device_id}/{quantity}")
def put_settings(device_id: str, quantity: str, body: SensorSettings):
    # analityka stosuje w następnym cyklu
    unknown = set(body.anomaly_off) - ANOMALY_METHODS
    if unknown:
        raise HTTPException(422, f"nieznane metody: {', '.join(sorted(unknown))}")
    params = {"device_id": device_id, "quantity": quantity, "in_fusion": body.in_fusion,
              "anomaly_off": sorted(set(body.anomaly_off))}
    if body.in_fusion and not body.anomaly_off:
        fetch(q.SETTINGS_DELETE, params)      # ustawienia domyślne: wiersz niepotrzebny
    else:
        fetch(q.SETTINGS_UPSERT, params)
    return {"device_id": device_id, "quantity": quantity, "in_fusion": body.in_fusion,
            "anomaly_off": params["anomaly_off"]}


# sterowanie

# musi się zgadzać z analytics/control.py
ACTUATORS = {"wentylator": "co2_ventilation", "alarm_okna": "rain_window"}
CONTROL_RULES = {
    "co2_ventilation": {"actuator": "wentylator", "modes": ["reactive", "predictive"], "default_mode": "predictive"},
    "rain_window": {"actuator": "alarm_okna", "modes": [], "default_mode": None},
    "advice_lights": {"actuator": None, "modes": [], "default_mode": None},
    "advice_cold_window": {"actuator": None, "modes": [], "default_mode": None},
}
MANUAL_HOLD = timedelta(minutes=30)
ADVICE_RULES = [r for r, cfg in CONTROL_RULES.items() if cfg["actuator"] is None]
# zalecenia starsze niż 30 min nieaktualne, poza „wyłącz światło” (ADVICE_ONCE)
ADVICE_FRESH = timedelta(minutes=35)
ADVICE_ONCE = {"advice_lights"}


def advice_reason(raw) -> str | None:
    try:
        return json.loads(raw).get("reason") if raw else None
    except (ValueError, AttributeError):
        return None


@app.get("/api/control")
def control():
    now = datetime.now(timezone.utc)
    last = {(r["location"], r["actuator"]): r for r in fetch(q.CONTROL_LAST)}
    acked = {(r["location"], r["actuator"]): r for r in fetch(q.CONTROL_ACKED)}
    manual = {(r["location"], r["actuator"]): r["ts"] for r in fetch(q.CONTROL_MANUAL)}
    locations = [r["location"] for r in fetch(q.CONTROL_LOCATIONS)]
    actuators = []
    for loc in locations:
        for act, rule in ACTUATORS.items():
            key = (loc, act)
            state = acked.get(key)
            hold = manual.get(key) + MANUAL_HOLD if key in manual else None
            actuators.append({"location": loc, "actuator": act, "rule": rule,
                              "on": None if state is None else state["ack_state"] == "on",
                              "since": None if state is None else state["ack_ts"],
                              "last_command": last.get(key),
                              "manual_hold_until": hold if hold and hold > now else None})
    saved = {r["rule"]: r for r in fetch(q.CONTROL_RULES)}
    rules = [{"rule": rule, "actuator": cfg["actuator"], "modes": cfg["modes"],
              "enabled": saved[rule]["enabled"] if rule in saved else True,
              "mode": (saved.get(rule) or {}).get("mode") or cfg["default_mode"]}
             for rule, cfg in CONTROL_RULES.items()]
    enabled = {r["rule"]: r["enabled"] for r in rules}
    advice = [{"location": r["location"], "rule": r["quantity"], "active": bool(r["value_bool"]), "ts": r["ts"],
               "reason": advice_reason(r["raw"])}
              for r in fetch(q.CONTROL_ADVICE, {"locations": locations, "quantities": ADVICE_RULES})
              if enabled.get(r["quantity"], True)
              and (r["quantity"] in ADVICE_ONCE or now - r["ts"] <= ADVICE_FRESH)]
    return {"actuators": actuators, "rules": rules, "advice": advice}


@app.get("/api/commands")
def commands(location: str | None = None, shadow: bool = True,
             limit: Annotated[int, Query(ge=1, le=5000)] = 100):
    # shadow=true: z decyzjami cienia
    return fetch(q.COMMANDS, {"location": location, "shadow": shadow, "limit": limit})


class ManualCommand(BaseModel):
    location: str
    actuator: str
    action: Literal["on", "off"]
    reason: str | None = None


@app.post("/api/commands", status_code=201)
def post_command(body: ManualCommand):
    # reguły tego elementu czekają 30 min
    if body.actuator not in ACTUATORS:
        raise HTTPException(422, f"nieznany element wykonawczy {body.actuator!r}")
    return fetch(q.COMMAND_INSERT, body.model_dump() | {"reason": body.reason or "polecenie ręczne"})[0]


class RuleSettings(BaseModel):
    enabled: bool = True
    mode: str | None = None


@app.put("/api/control/rules/{rule}")
def put_rule(rule: str, body: RuleSettings):
    # tryb: reactive | predictive
    cfg = CONTROL_RULES.get(rule)
    if cfg is None:
        raise HTTPException(404, f"nieznana reguła {rule!r}")
    if body.mode is not None and body.mode not in cfg["modes"]:
        raise HTTPException(422, f"niedozwolony tryb {body.mode!r}")
    fetch(q.CONTROL_RULE_UPSERT, {"rule": rule, "enabled": body.enabled, "mode": body.mode})
    return {"rule": rule, "enabled": body.enabled, "mode": body.mode or cfg["default_mode"]}
