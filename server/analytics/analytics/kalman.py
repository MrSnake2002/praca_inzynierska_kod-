# Kalman 1D, błądzenie losowe: P += q*dt, K = P/(P+r)
# bramka: nu^2/S > GATE -> odrzucenie, seria odrzuceń -> restart
from dataclasses import dataclass, field
from datetime import datetime

GATE = 9.0                 # chi^2(1) dla 3 sigma
RESET_AFTER = 6            # tyle odrzuceń z rzędu (z dowolnych czujników) powoduje ponowny start

# q [jedn.^2/min]: temp. ~0,8 °C/h, wilg. ~2,4 %/h
PROCESS_NOISE = {
    "temperature": 0.01,
    "humidity": 0.1,
    "co2": 400.0,
    "tvoc": 400.0,
    "illuminance": 2500.0,
}
DEFAULT_RELATIVE_Q = 0.0005    # dla innych wielkości: q = (0,022 * |x|)^2 na minutę


@dataclass
class State:
    x: float
    p: float
    t: datetime
    rejected_streak: int = 0


@dataclass
class Step:
    device_id: str
    z: float
    accepted: bool
    nis: float             # znormalizowany kwadrat innowacji nu^2 / S


@dataclass
class Result:
    state: State
    steps: list[Step] = field(default_factory=list)
    resets: int = 0


def process_noise(quantity: str, x: float) -> float:
    q = PROCESS_NOISE.get(quantity)
    if q is not None:
        return q
    return max(DEFAULT_RELATIVE_Q * x * x, 1e-9)


def predict(s: State, t: datetime, q: float) -> State:
    dt = max((t - s.t).total_seconds() / 60, 0.0)
    return State(s.x, s.p + q * dt, max(t, s.t), s.rejected_streak)


def update(s: State, z: float, r: float, gate: float = GATE) -> tuple[State, bool, float]:
    nu = z - s.x
    S = s.p + r
    nis = nu * nu / S
    if nis > gate:
        return State(s.x, s.p, s.t, s.rejected_streak + 1), False, nis
    k = s.p / S
    return State(s.x + k * nu, (1 - k) * s.p, s.t, 0), True, nis


def run(state: State | None, readings: list[tuple[datetime, str, float, float]], quantity: str) -> Result | None:
    # rosnąco w czasie, starsze niż stan pomijane
    readings = sorted(readings, key=lambda r: r[0])
    if state is not None:
        readings = [r for r in readings if r[0] > state.t]
    if not readings:
        return Result(state) if state else None
    result = Result(state) if state else None
    recent: list[tuple[datetime, str, float, float]] = []
    for ts, device, z, sigma in readings:
        r = sigma * sigma
        if result is None:
            result = Result(State(z, r, ts))
            result.steps.append(Step(device, z, True, 0.0))
            continue
        s = predict(result.state, ts, process_noise(quantity, result.state.x))
        s, ok, nis = update(s, z, r)
        result.state = s
        result.steps.append(Step(device, z, ok, nis))
        recent = [] if ok else recent + [(ts, device, z, sigma)]
        if s.rejected_streak >= RESET_AFTER:
            # Ponowny start od średniej ważonej odrzuconych odczytów.
            w = [1 / (rr[3] ** 2) for rr in recent]
            x0 = sum(wi * rr[2] for wi, rr in zip(w, recent)) / sum(w)
            result.state = State(x0, 1 / sum(w), ts)
            result.resets += 1
            recent = []
    return result
