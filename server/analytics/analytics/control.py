# polecenia -> commands (pending), ingest wysyła na MQTT
# stan bezpieczny: reguła wyłączona, brak danych albo anomalia wejścia
# blokada 30 min po poleceniu ręcznym
from dataclasses import dataclass
from datetime import datetime, timedelta

# ten sam schemat w api i ingest (kto pierwszy, ten tworzy)
SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    id        bigserial   PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    location  text        NOT NULL,
    actuator  text        NOT NULL,
    action    text        NOT NULL,             -- on | off
    source    text        NOT NULL,             -- auto | manual
    rule      text,
    mode      text,
    reason    text,
    status    text        NOT NULL DEFAULT 'pending',   -- pending | sent | acked | failed | shadow | expired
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

CO2_ON = 1000.0
CO2_OFF = 900.0
FORECAST_HORIZON_MIN = 15.0
REACTIVE, PREDICTIVE = "reactive", "predictive"
MANUAL_HOLD = timedelta(minutes=30)
EMPTY_FOR = timedelta(minutes=15)
COLD_DROP = 2.0

RULES = {
    "co2_ventilation": {"actuator": "wentylator", "min_switch": timedelta(minutes=5), "default_mode": PREDICTIVE},
    "rain_window": {"actuator": "alarm_okna", "min_switch": timedelta(minutes=1), "default_mode": None},
    "advice_lights": {"actuator": None, "min_switch": None, "default_mode": None},
    "advice_cold_window": {"actuator": None, "min_switch": None, "default_mode": None},
}


@dataclass
class Inputs:
    co2: float | None = None
    minutes_to_limit: float | None = None
    presence: float | None = None          # prawdopodobieństwo 0..1
    window_open: bool | None = None
    rain: bool | None = None
    temperature: float | None = None
    temperature_at_open: float | None = None
    last_presence: datetime | None = None   # ostatnia chwila, gdy fuzja widziała obecność
    anomalies: frozenset[str] = frozenset() # wielkości z bieżącą anomalią (co2, rain_level, ...)


@dataclass
class State:
    on: bool = False
    since: datetime | None = None           # chwila ostatniego przełączenia


@dataclass
class Decision:
    on: bool
    reason: str


# anomalie wejść -> stan bezpieczny
CO2_INPUTS = {"co2", "co2_voltage"}
RAIN_INPUTS = {"rain_level", "rain"}


def co2_decision(inp: Inputs, mode: str, current: bool) -> Decision:
    if inp.co2 is None:
        return Decision(False, "brak danych CO2")
    if inp.anomalies & CO2_INPUTS:
        return Decision(False, "anomalia czujnika CO2")
    present = inp.presence is not None and inp.presence >= 0.5
    if inp.window_open:
        return Decision(False, "okno otwarte")
    if not present:
        return Decision(False, "nikogo nie ma")
    forecast = (mode == PREDICTIVE and inp.minutes_to_limit is not None
                and inp.minutes_to_limit <= FORECAST_HORIZON_MIN)
    if inp.co2 >= CO2_ON:
        return Decision(True, f"CO2 {inp.co2:.0f} ppm >= {CO2_ON:.0f}")
    if forecast:
        return Decision(True, f"prognoza: {CO2_ON:.0f} ppm za {inp.minutes_to_limit:.0f} min")
    if current and inp.co2 >= CO2_OFF:
        return Decision(True, f"CO2 {inp.co2:.0f} ppm, histereza do {CO2_OFF:.0f}")
    return Decision(False, f"CO2 {inp.co2:.0f} ppm")


def rain_decision(inp: Inputs) -> Decision:
    if inp.rain is None or inp.window_open is None:
        return Decision(False, "brak danych deszczu" if inp.rain is None else "brak danych okna")
    if inp.anomalies & RAIN_INPUTS:
        return Decision(False, "anomalia czujnika deszczu")
    if inp.rain and inp.window_open:
        return Decision(True, "pada, a okno jest otwarte")
    return Decision(False, "okno zamknięte" if not inp.window_open else "nie pada")


def switch(state: State, d: Decision | None, now: datetime, min_switch: timedelta) -> Decision | None:
    # None = bez zmiany albo za wcześnie
    if d is None or d.on == state.on:
        return None
    if state.since is not None and now - state.since < min_switch:
        return None
    return d


def advice_lights(inp: Inputs, now: datetime) -> Decision | None:
    if inp.presence is None:
        return None
    if inp.presence >= 0.5:
        return Decision(False, "ktoś jest")
    empty_since = inp.last_presence
    if empty_since is not None and now - empty_since < EMPTY_FOR:
        return Decision(False, "pusto od niedawna")
    return Decision(True, "nikogo nie ma od 15 min: wyłącz światło")


def advice_cold_window(inp: Inputs) -> Decision | None:
    if inp.window_open is None:
        return None
    if not inp.window_open or inp.temperature is None or inp.temperature_at_open is None:
        return Decision(False, "okno zamknięte" if not inp.window_open else "brak temperatury")
    drop = inp.temperature_at_open - inp.temperature
    if drop >= COLD_DROP:
        return Decision(True, f"temperatura spadła o {drop:.1f} °C od otwarcia okna: zamknij okno")
    return Decision(False, f"spadek {drop:.1f} °C")


# baza

LAST_STATE = """
SELECT action, ts, source FROM commands
WHERE location = %(location)s AND actuator = %(actuator)s AND status NOT IN ('shadow', 'expired')
ORDER BY ts DESC, id DESC LIMIT 1
"""
LAST_SHADOW = """
SELECT action, ts FROM commands
WHERE location = %(location)s AND actuator = %(actuator)s AND status = 'shadow' AND mode = %(mode)s
ORDER BY ts DESC, id DESC LIMIT 1
"""
LAST_MANUAL = """
SELECT max(ts) FROM commands WHERE location = %(location)s AND actuator = %(actuator)s AND source = 'manual'
"""
INSERT_COMMAND = """
INSERT INTO commands (ts, location, actuator, action, source, rule, mode, reason, status)
VALUES (%(ts)s, %(location)s, %(actuator)s, %(action)s, 'auto', %(rule)s, %(mode)s, %(reason)s, %(status)s)
"""
RULE_SETTINGS = "SELECT rule, enabled, mode FROM control_rules"


def ensure_schema(conn) -> None:
    conn.execute(SCHEMA)


def rule_settings(conn) -> dict[str, tuple[bool, str | None]]:
    out = {r: (True, cfg["default_mode"]) for r, cfg in RULES.items()}
    for rule, enabled, mode in conn.execute(RULE_SETTINGS).fetchall():
        if rule in out:
            out[rule] = (enabled, mode or out[rule][1])
    return out


def _state(row) -> State:
    return State(row[0] == "on", row[1]) if row else State()


def disabled_off(row) -> Decision | None:
    # wyłącza tylko to, co reguła włączyła
    if row and row[0] == "on" and row[2] == "auto":
        return Decision(False, "reguła wyłączona")
    return None


def run(conn, location: str, inp: Inputs, now: datetime) -> list[dict]:
    # polecenia (z cieniem) i zalecenia
    settings = rule_settings(conn)
    out: list[dict] = []

    def emit(rule: str, actuator: str, d: Decision, mode: str | None, status: str) -> None:
        row = {"ts": now, "location": location, "actuator": actuator, "action": "on" if d.on else "off",
               "rule": rule, "mode": mode, "reason": d.reason, "status": status}
        conn.execute(INSERT_COMMAND, row)
        out.append(row)

    for rule in ("co2_ventilation", "rain_window"):
        enabled, mode = settings[rule]
        actuator, min_switch = RULES[rule]["actuator"], RULES[rule]["min_switch"]
        key = {"location": location, "actuator": actuator}
        last = conn.execute(LAST_STATE, key).fetchone()
        state = _state(last)
        manual = conn.execute(LAST_MANUAL, key).fetchone()[0]
        held = manual is not None and now - manual < MANUAL_HOLD
        if not enabled:
            d = disabled_off(last)
            if d:
                emit(rule, actuator, d, mode, "pending")
        if rule == "co2_ventilation":
            if enabled and not held:
                d = switch(state, co2_decision(inp, mode, state.on), now, min_switch)
                if d:
                    emit(rule, actuator, d, mode, "pending")
            # tryb cienia do porównania (T11)
            other = REACTIVE if mode == PREDICTIVE else PREDICTIVE
            shadow = _state(conn.execute(LAST_SHADOW, key | {"mode": other}).fetchone())
            d = switch(shadow, co2_decision(inp, other, shadow.on), now, min_switch)
            if d:
                emit(rule, actuator, d, other, "shadow")
        elif enabled and not held:
            d = switch(state, rain_decision(inp), now, min_switch)
            if d:
                emit(rule, actuator, d, None, "pending")

    advices = {"advice_lights": advice_lights(inp, now), "advice_cold_window": advice_cold_window(inp)}
    for rule, d in advices.items():
        if d is not None and settings[rule][0]:
            out.append({"advice": rule, "on": d.on, "reason": d.reason})
    return out
