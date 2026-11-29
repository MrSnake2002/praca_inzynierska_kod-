# V = max wskaźników cząstkowych, kontekst: okno i obecność, histereza 0,1
# progi przybliżone (1000 ppm, EN 16798-1)
from dataclasses import dataclass, field
from datetime import datetime, timedelta

# wielkość -> (a: wskaźnik 0, b: wskaźnik 1)
THRESHOLDS = {
    "co2": (800.0, 1400.0),        # ppm
    "humidity": (60.0, 75.0),      # %
    "tvoc": (500.0, 1500.0),       # ppb
}
OK, AIR, URGENT, AIRING = 0, 1, 2, 3          # kody stanu (ventilation_state)
STATE_NAMES = {OK: "ok", AIR: "wietrz", URGENT: "pilnie", AIRING: "wietrzenie trwa"}
LEVEL_UP = {AIR: 1 / 3, URGENT: 1.0}          # V od którego wchodzi poziom (CO2 1000 i 1400 ppm)
HYSTERESIS = 0.1

CO2_LIMIT = 1000.0
MIN_SLOPE = 2.0                 # ppm/min; wolniejszy wzrost to szum
MIN_POINTS = 5
MAX_MINUTES = 120.0             # dalej przybliżenie liniowe traci sens
INEFFECTIVE_AFTER = timedelta(minutes=10)
CAN_CLOSE_CO2 = 800.0
CAN_CLOSE_RH = 60.0


def indicator(quantity: str, x: float) -> float:
    a, b = THRESHOLDS[quantity]
    return min(1.0, max(0.0, (x - a) / (b - a)))


def level(v: float, previous: int | None) -> int:
    # z histerezą
    raw = URGENT if v >= LEVEL_UP[URGENT] else AIR if v >= LEVEL_UP[AIR] else OK
    if previous is None or raw >= previous:
        return raw
    # spadek dopiero wyraźnie poniżej progu
    lvl = previous
    while lvl > raw and v < LEVEL_UP[lvl] - HYSTERESIS:
        lvl -= 1
    return lvl


def slope(points: list[tuple[datetime, float]]) -> float | None:
    # nachylenie MNK [jedn./min]
    if len(points) < MIN_POINTS:
        return None
    t0 = points[0][0]
    xs = [(t - t0).total_seconds() / 60 for t, _ in points]
    ys = [y for _, y in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx


def minutes_to_limit(current: float, s: float | None) -> float | None:
    if s is None or s < MIN_SLOPE or current >= CO2_LIMIT:
        return None
    m = (CO2_LIMIT - current) / s
    return m if m <= MAX_MINUTES else None


@dataclass
class Inputs:
    values: dict[str, float]                       # co2 / humidity / tvoc (aktualne)
    sigmas: dict[str, float] = field(default_factory=dict)
    window_open: bool | None = None                # None: brak kontaktronu okna
    open_since: datetime | None = None
    presence: float | None = None                  # prawdopodobieństwo 0..1, None: brak fuzji obecności
    co2_history: list[tuple[datetime, float]] = field(default_factory=list)


@dataclass
class Result:
    need: float                 # V 0..1
    uncertainty: float | None
    level: int                  # poziom samego powietrza (do histerezy)
    state: int
    minutes: float | None
    flags: list[str]
    raw: dict


def evaluate(inp: Inputs, now: datetime, previous_level: int | None = None) -> Result | None:
    parts = {q: indicator(q, x) for q, x in inp.values.items() if q in THRESHOLDS}
    if not parts:
        return None
    decisive = max(sorted(parts), key=lambda q: parts[q])
    v = parts[decisive]
    a, b = THRESHOLDS[decisive]
    sigma = inp.sigmas.get(decisive)
    unc = sigma / (b - a) if sigma and 0 < v < 1 else (0.0 if sigma else None)
    lvl = level(v, previous_level)
    s = slope(inp.co2_history)
    flags: list[str] = []
    minutes = None
    if inp.window_open:
        state = AIRING
        if inp.open_since and now - inp.open_since >= INEFFECTIVE_AFTER and s is not None and s >= 0:
            flags.append("ventilation_ineffective")
        co2, rh = inp.values.get("co2"), inp.values.get("humidity")
        if co2 is not None and co2 < CAN_CLOSE_CO2 and (rh is None or rh < CAN_CLOSE_RH):
            flags.append("can_close")
    else:
        state = lvl
        if inp.presence is not None and inp.presence < 0.5:
            state = max(OK, lvl - 1)
            flags.append("empty_room")
        if "co2" in inp.values:
            minutes = minutes_to_limit(inp.values["co2"], s)
    raw = {"parts": {q: round(c, 3) for q, c in sorted(parts.items())}, "decisive": decisive,
           "inputs": {q: round(x, 1) for q, x in sorted(inp.values.items())}, "level": lvl,
           "window": None if inp.window_open is None else ("open" if inp.window_open else "closed"),
           "presence": None if inp.presence is None else round(inp.presence, 2),
           "slope_ppm_min": None if s is None else round(s, 2)}
    return Result(v, unc, lvl, state, minutes, flags, raw)
