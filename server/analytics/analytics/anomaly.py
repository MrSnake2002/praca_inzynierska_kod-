# range, spike, zscore (mediana/MAD), stuck, missing
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

# granice fizyczne i max tempo zmian na minutę
LIMITS = {
    "temperature": {"range": (-20.0, 60.0), "rate": 2.0},
    "humidity": {"range": (0.0, 100.0), "rate": 10.0},
    "tvoc": {"range": (0.0, 60000.0), "rate": None},
    "illuminance": {"range": (0.0, 100000.0), "rate": None},
    "target_distance": {"range": (0.0, 10.0), "rate": None},
    "co2_voltage": {"range": (0.0, 5.0), "rate": None},
    "co2": {"range": (300.0, 10000.0), "rate": None},   # MG-811 (SEN0159): zakres pomiarowy 400–10000 ppm
    "rain_level": {"range": (0.0, 100.0), "rate": None},
}
# bez z-score: szybkozmienne, techniczne i analogowe z Arduino (szum ADC, opad skokowo)
NO_ZSCORE = {"target_distance", "illuminance", "battery", "link_quality", "rain_level", "co2_voltage"}
# min. odchylenie dla z-score, inaczej przy MAD ~ 0 każda zmiana daje ogromny z
MIN_DEVIATION = {"co2": 200.0}   # MG-811: dokładność rzędu ±10% i niestabilne zasilanie grzałki
# stuck tylko dla wielkości, które zawsze trochę pływają
STUCK_QUANTITIES = {"temperature", "humidity"}

Z_THRESHOLD = 5.0
MAD_TO_SIGMA = 1.4826        # dla rozkładu normalnego sigma = 1.4826 * MAD
MIN_HISTORY = 10             # mniej punktów w oknie: za mało, by ocenić z-score
ZSCORE_WINDOW = timedelta(hours=1)
STUCK_WINDOW = timedelta(hours=2)
STUCK_MIN_POINTS = 60
MISSING_AFTER = timedelta(minutes=15)


@dataclass(frozen=True)
class Point:
    ts: datetime
    value: float


@dataclass(frozen=True)
class Anomaly:
    method: str
    score: float
    threshold: float
    detail: str


def check_range(quantity: str, p: Point) -> Anomaly | None:
    lim = LIMITS.get(quantity)
    if not lim:
        return None
    lo, hi = lim["range"]
    if lo <= p.value <= hi:
        return None
    return Anomaly("range", p.value, hi if p.value > hi else lo, f"poza zakresem [{lo}, {hi}]")


def check_spike(quantity: str, p: Point, prev: Point | None, baseline: float | None = None) -> Anomaly | None:
    # powrót w stronę baseline to nie skok
    lim = LIMITS.get(quantity)
    if not lim or lim["rate"] is None or prev is None:
        return None
    if baseline is not None and abs(p.value - baseline) < abs(prev.value - baseline):
        return None
    minutes = max((p.ts - prev.ts).total_seconds() / 60, 1 / 6)  # co najmniej 10 s, by nie dzielić przez ~0
    rate = abs(p.value - prev.value) / minutes
    if rate <= lim["rate"]:
        return None
    return Anomaly("spike", rate, lim["rate"], f"zmiana {p.value - prev.value:+.2f} w {minutes:.1f} min")


def check_zscore(quantity: str, p: Point, history: list[Point], sigma_floor: float) -> Anomaly | None:
    # z = (x - mediana) / (1.4826 * MAD), sigma_floor przy płaskim szeregu
    if quantity in NO_ZSCORE or len(history) < MIN_HISTORY:
        return None
    values = [h.value for h in history]
    med = median(values)
    mad = median(abs(v - med) for v in values)
    scale = max(MAD_TO_SIGMA * mad, sigma_floor, MIN_DEVIATION.get(quantity, 0.0) / Z_THRESHOLD)
    if scale <= 0:
        return None
    z = abs(p.value - med) / scale
    if z <= Z_THRESHOLD:
        return None
    return Anomaly("zscore", z, Z_THRESHOLD, f"mediana {med:.2f}, skala {scale:.2f}")


def check_stuck(quantity: str, p: Point, history: list[Point]) -> Anomaly | None:
    if quantity not in STUCK_QUANTITIES:
        return None
    window = [h for h in history if p.ts - h.ts <= STUCK_WINDOW] + [p]
    if len(window) < STUCK_MIN_POINTS or (p.ts - window[0].ts) < STUCK_WINDOW * 0.9:
        return None
    if len({h.value for h in window}) > 1:
        return None
    return Anomaly("stuck", len(window), STUCK_MIN_POINTS, f"stała wartość {p.value} od {window[0].ts:%H:%M}")


def check_missing(last_ts: datetime, now: datetime, min_gap: timedelta = timedelta(0)) -> Anomaly | None:
    limit = max(MISSING_AFTER, min_gap)
    silence = now - last_ts
    if silence <= limit:
        return None
    return Anomaly("missing", silence.total_seconds() / 60, limit.total_seconds() / 60,
                   f"brak danych od {silence.total_seconds() / 60:.0f} min")


def detect(quantity: str, p: Point, history: list[Point], sigma_floor: float = 0.0,
           baseline: float | None = None) -> list[Anomaly]:
    # history: punkty sprzed p (do 2 h), rosnąco
    prev = history[-1] if history else None
    recent = [h for h in history if p.ts - h.ts <= ZSCORE_WINDOW]
    found = [check_range(quantity, p), check_spike(quantity, p, prev, baseline),
             check_zscore(quantity, p, recent, sigma_floor), check_stuck(quantity, p, history)]
    return [a for a in found if a]
