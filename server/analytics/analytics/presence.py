# naiwny Bayes w log-szansach: logit(P) = logit(P0) + sum ln(LR_i)
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import exp, log

PRIOR = 0.3

# (LR gdy czujnik wskazuje obecność/zdarzenie, LR gdy wskazuje brak)
# LR założone, do podmiany wynikami T8 (LR+ = TPR/FPR, LR- = (1-TPR)/(1-FPR))
#   radar:  TPR ~0,87, FPR ~0,10  ->  LR+ ~9,  LR- ~0,15
#   PIR:    TPR ~0,30, FPR ~0,05  ->  LR+ = 6, LR- ~0,7   (nie widzi siedzącego)
LIKELIHOOD = {
    "presence": (9.0, 0.15),        # radar mmWave: wykrywa oddech, więc "brak" jest silnym dowodem
    "occupancy": (6.0, 0.7),        # PIR: nie widzi osoby siedzącej bez ruchu, "brak" to słaby dowód
    "door_change": (3.0, 1.0),      # zmiana stanu drzwi/okna w ostatnich minutach
    # nagły skok światła = ktoś przełączył lampę, brak skoku nic nie mówi
    "light_change": (4.0, 1.0),
    # zamknięty pokój: stan sprzed zamknięcia drzwi się utrzymuje
    "sealed_occupied": (30.0, 1.0),  # po zamknięciu drzwi ktoś był wykryty
    "sealed_empty": (0.05, 1.0),     # po zamknięciu drzwi nikt nie był wykryty
}

@dataclass(frozen=True)
class Evidence:
    source: str      # device_id
    kind: str        # klucz z LIKELIHOOD
    active: bool


def probability(evidence: list[Evidence], prior: float = PRIOR) -> tuple[float, dict[str, float]]:
    # P(obecność) + wkład czujników (ln LR)
    logit = log(prior / (1 - prior))
    contributions: dict[str, float] = {}
    for e in evidence:
        lr_on, lr_off = LIKELIHOOD[e.kind]
        c = log(lr_on if e.active else lr_off)
        contributions[f"{e.source}:{e.kind}"] = round(c, 3)
        logit += c
    return 1 / (1 + exp(-logit)), contributions


# po zamknięciu drzwi radar może jeszcze widzieć wychodzącego
SEAL_SETTLE = timedelta(minutes=2)


def closed_since(door_rows: list[tuple[datetime, bool]]) -> datetime | None:
    # door_rows rosnąco; zamknięte cały czas -> pierwszy rekord
    if not door_rows or not door_rows[-1][1]:
        return None
    since = door_rows[-1][0]
    for ts, closed in reversed(door_rows):
        if not closed:
            break
        since = ts
    return since


def sealed_room(device_id: str, door_rows: list[tuple[datetime, bool]], detections: list[datetime],
                now: datetime, settle: timedelta = SEAL_SETTLE) -> Evidence | None:
    # detections: wykrycia radaru lub PIR
    since = closed_since(door_rows)
    if since is None or now - since < settle:
        return None
    if any(ts >= since + settle for ts in detections):
        return Evidence(device_id, "sealed_occupied", True)
    return Evidence(device_id, "sealed_empty", True)


# skok: >= LIGHT_MIN_LX i >= LIGHT_REL, odczyty blisko w czasie
LIGHT_MIN_LX = 30.0
LIGHT_REL = 0.5
LIGHT_MAX_GAP = timedelta(minutes=10)


def light_switched(rows: list[tuple[datetime, float]], since: datetime,
                   min_lx: float = LIGHT_MIN_LX, rel: float = LIGHT_REL,
                   max_gap: timedelta = LIGHT_MAX_GAP) -> bool:
    # rows: (ts, lx) rosnąco
    for (t0, a), (t1, b) in zip(rows, rows[1:]):
        if t1 <= since or t1 - t0 > max_gap:
            continue
        d = abs(b - a)
        if d >= min_lx and d >= rel * max(a, b):
            return True
    return False
