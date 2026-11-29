# drift, battery, link, consistency (PIR vs radar, CO2 w pustym pokoju), stuck radaru
# progi przybliżone, do dostrojenia
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from .anomaly import MAD_TO_SIGMA, Anomaly
from .ventilation import slope

# dryf: CUSUM różnicy czujnik - fuzja (średnie 10 min), odniesienie 24-48 h temu
DRIFT_QUANTITIES = ("temperature", "humidity")
DRIFT_BUCKET = timedelta(minutes=10)
DRIFT_WINDOW = timedelta(hours=24)            # okno CUSUM
DRIFT_REFERENCE = timedelta(hours=24)         # okres odniesienia przed oknem CUSUM
DRIFT_MIN_REFERENCE = 36                      # co najmniej 6 h danych odniesienia (36 x 10 min)
DRIFT_K = 0.5                                 # luz (w sigma): mniejsze odchylenia się nie sumują
DRIFT_H = 8.0                                 # próg alarmu (w sigma)
DRIFT_SIGMA_FLOOR = {"temperature": 0.1, "humidity": 0.5}   # najmniejszy przyjęty rozrzut różnicy

# Zigbee
BATTERY_LOW = 20.0            # %
LINK_LOW = 30.0               # link_quality (LQI 0-255); poniżej łącze zrywa się i gubi wiadomości

# PIR vs radar
PIR_RADAR_WINDOW = timedelta(hours=2)
PIR_MIN_DETECTIONS = 3        # tyle wykryć ruchu PIR w oknie, a radar ani razu "obecny"

# CO2 w zamkniętym pustym pokoju
CO2_EMPTY_WINDOW = timedelta(minutes=30)
CO2_EMPTY_SLOPE = 5.0         # ppm/min, czyli ok. 150 ppm w 30 min; jedna osoba w małym pokoju daje 1-3 ppm/min
CO2_EMPTY_MIN_POINTS = 10

# radar obecny bez przerwy
PRESENCE_STUCK_WINDOW = timedelta(hours=24)
PRESENCE_STUCK_MIN_POINTS = 50   # Zigbee powtarza stan co kilka minut


@dataclass(frozen=True)
class Found:
    # anomalia + początek epizodu
    anomaly: Anomaly
    start: datetime
    value: float | None = None


def cusum(residuals: list[tuple[datetime, float]], mu0: float, sigma: float,
          k: float = DRIFT_K) -> tuple[float, int, datetime | None]:
    # -> (max suma w sigma, kierunek, początek serii)
    hi = lo = 0.0
    hi_start = lo_start = None
    for ts, r in residuals:
        z = (r - mu0) / sigma
        if hi == 0.0:
            hi_start = ts
        if lo == 0.0:
            lo_start = ts
        hi = max(0.0, hi + z - k)
        lo = max(0.0, lo - z - k)
    if hi >= lo:
        return hi, 1, hi_start if hi > 0 else None
    return lo, -1, lo_start


def check_drift(quantity: str, sensor: dict[datetime, float], fusion: dict[datetime, float],
                now: datetime, h: float = DRIFT_H) -> Found | None:
    # średnie 10 min z 48 h
    split = now - DRIFT_WINDOW
    residuals = sorted((t, v - fusion[t]) for t, v in sensor.items() if t in fusion)
    reference = [r for t, r in residuals if t < split]
    recent = [(t, r) for t, r in residuals if t >= split]
    if len(reference) < DRIFT_MIN_REFERENCE or not recent:
        return None
    mu0 = median(reference)
    mad = median(abs(r - mu0) for r in reference)
    sigma = max(MAD_TO_SIGMA * mad, DRIFT_SIGMA_FLOOR.get(quantity, 0.0))
    if sigma <= 0:
        return None
    s, direction, start = cusum(recent, mu0, sigma)
    if s <= h or start is None:
        return None
    last = recent[-1][1]
    return Found(Anomaly("drift", s, h, f"różnica względem fuzji {last:+.2f} (zwykle {mu0:+.2f}), "
                                        f"{'w górę' if direction > 0 else 'w dół'} od {start:%d.%m %H:%M}"),
                 start, last)


def check_battery(value: float | None) -> Anomaly | None:
    if value is None or value >= BATTERY_LOW:
        return None
    return Anomaly("battery", value, BATTERY_LOW, f"bateria {value:.0f}% (próg {BATTERY_LOW:.0f}%)")


def check_link(value: float | None) -> Anomaly | None:
    if value is None or value >= LINK_LOW:
        return None
    return Anomaly("link", value, LINK_LOW, f"jakość łącza {value:.0f} (próg {LINK_LOW:.0f})")


def check_pir_radar(pir_detections: list[datetime], radar_states: list[tuple[datetime, bool]],
                    now: datetime) -> Found | None:
    # PIR widzi ruch, radar nikogo -> podejrzany radar
    since = now - PIR_RADAR_WINDOW
    pir = [t for t in pir_detections if t > since]
    radar = [(t, v) for t, v in radar_states if t > since]
    if len(pir) < PIR_MIN_DETECTIONS or not radar or any(v for _, v in radar):
        return None
    return Found(Anomaly("consistency", len(pir), PIR_MIN_DETECTIONS,
                         f"PIR wykrył ruch {len(pir)} razy w {PIR_RADAR_WINDOW.total_seconds() / 3600:.0f} h, "
                         f"radar nie widział nikogo"), since)


def all_closed(states: list[tuple[datetime, bool]], since: datetime) -> bool:
    # bez stanu sprzed since -> False
    before = [v for t, v in states if t <= since]
    after = [v for t, v in states if t > since]
    return bool(before) and before[-1] and all(after)


def check_co2_empty_room(co2: list[tuple[datetime, float]], presence: list[tuple[datetime, bool]],
                         openings: dict[str, list[tuple[datetime, bool]]], now: datetime) -> Found | None:
    # openings: urządzenie -> [(czas, zamknięte)]
    since = now - CO2_EMPTY_WINDOW
    points = [(t, v) for t, v in co2 if t > since]
    occupied = [v for t, v in presence if t > since]
    if len(points) < CO2_EMPTY_MIN_POINTS or not occupied or any(occupied) or not openings:
        return None
    if not all(all_closed(states, since) for states in openings.values()):
        return None
    s = slope(points)
    if s is None or s < CO2_EMPTY_SLOPE:
        return None
    return Found(Anomaly("consistency", s, CO2_EMPTY_SLOPE,
                         f"CO₂ rośnie {s:.1f} ppm/min w pustym pokoju przy zamkniętych oknach i drzwiach"),
                 points[0][0], points[-1][1])


def check_presence_stuck(states: list[tuple[datetime, bool]], now: datetime) -> Found | None:
    # np. wentylator albo firanka
    since = now - PRESENCE_STUCK_WINDOW
    window = [(t, v) for t, v in states if t > since]
    if len(window) < PRESENCE_STUCK_MIN_POINTS or window[0][0] > since + timedelta(hours=1):
        return None
    if not all(v for _, v in window):
        return None
    return Found(Anomaly("stuck", len(window), PRESENCE_STUCK_MIN_POINTS,
                         f"obecność bez przerwy od {window[0][0]:%d.%m %H:%M}"), window[0][0])
