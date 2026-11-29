# naive, linear (30 min), holt; przedział ~95% z błędów jednokrokowych
from dataclasses import dataclass
from math import sqrt

Z95 = 1.96
LINEAR_WINDOW = 30           # minut
MIN_POINTS = 30              # minimalna długość historii (minuty) do prognozy
ALPHAS = (0.1, 0.2, 0.3, 0.5, 0.7, 0.9)
BETAS = (0.01, 0.05, 0.1, 0.2)


@dataclass(frozen=True)
class Forecast:
    method: str
    horizon: int        # minut
    value: float
    lower: float
    upper: float


def _std(errors: list[float]) -> float:
    if len(errors) < 2:
        return 0.0
    m = sum(errors) / len(errors)
    return sqrt(sum((e - m) ** 2 for e in errors) / (len(errors) - 1))


def naive(y: list[float], horizons: list[int]) -> list[Forecast]:
    sigma = _std([b - a for a, b in zip(y, y[1:])])  # błąd persystencji dla kroku 1
    return [Forecast("naive", h, y[-1], y[-1] - Z95 * sigma * sqrt(h), y[-1] + Z95 * sigma * sqrt(h))
            for h in horizons]


def linear(y: list[float], horizons: list[int], window: int = LINEAR_WINDOW) -> list[Forecast]:
    w = y[-window:]
    n = len(w)
    xs = range(n)
    mx, my = (n - 1) / 2, sum(w) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (v - my) for x, v in zip(xs, w)) / sxx if sxx else 0.0
    intercept = my - slope * mx
    sigma = _std([v - (intercept + slope * x) for x, v in zip(xs, w)])
    out = []
    for h in horizons:
        x = n - 1 + h
        # niepewność rośnie z odległością od środka okna (jak w przedziale predykcji regresji)
        spread = sigma * sqrt(1 + 1 / n + (x - mx) ** 2 / sxx) if sxx else sigma
        v = intercept + slope * x
        out.append(Forecast("linear", h, v, v - Z95 * spread, v + Z95 * spread))
    return out


def holt_fit(y: list[float], alpha: float, beta: float) -> tuple[float, float, list[float]]:
    # poziom, trend, błędy jednokrokowe
    level, trend = y[0], y[1] - y[0]
    errors = []
    for v in y[1:]:
        pred = level + trend
        errors.append(v - pred)
        new_level = alpha * v + (1 - alpha) * (level + trend)
        trend = beta * (new_level - level) + (1 - beta) * trend
        level = new_level
    return level, trend, errors


def holt(y: list[float], horizons: list[int]) -> list[Forecast]:
    best = None
    for a in ALPHAS:
        for b in BETAS:
            level, trend, errors = holt_fit(y, a, b)
            sse = sum(e * e for e in errors[5:])  # pomijamy rozbieg
            if best is None or sse < best[0]:
                best = (sse, a, b, level, trend, errors)
    _, a, b, level, trend, errors = best
    sigma = _std(errors[5:])
    out = []
    for h in horizons:
        # wariancja błędu prognozy h-krokowej w modelu Holta (addytywny błąd)
        var = 1 + sum((a * (1 + j * b)) ** 2 for j in range(1, h))
        v = level + h * trend
        spread = sigma * sqrt(var)
        out.append(Forecast("holt", h, v, v - Z95 * spread, v + Z95 * spread))
    return out


METHODS = (naive, linear, holt)


def forecast_all(y: list[float], horizons: list[int]) -> list[Forecast]:
    # y: minutowy, bez luk, od najstarszego
    if len(y) < MIN_POINTS:
        return []
    return [f for method in METHODS for f in method(y, horizons)]
