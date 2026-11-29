# średnia ważona 1/sigma^2, niezgodne odrzucane testem chi
from dataclasses import dataclass, field
from math import sqrt
from statistics import median


@dataclass(frozen=True)
class Reading:
    device_id: str
    value: float
    sigma: float


@dataclass
class Fused:
    value: float
    sigma: float | None
    used: list[Reading]
    rejected: list[Reading] = field(default_factory=list)


def weighted_mean(readings: list[Reading]) -> tuple[float, float]:
    weights = [1.0 / (r.sigma ** 2) for r in readings]
    total = sum(weights)
    value = sum(w * r.value for w, r in zip(weights, readings)) / total
    return value, sqrt(1.0 / total)


def fuse(readings: list[Reading], k: float = 3.0) -> Fused | None:
    # odrzuca najbardziej niezgodny, dopóki zostają >= 2
    used = [r for r in readings if r.sigma > 0]
    if not used:
        return None
    rejected: list[Reading] = []
    while True:
        value, sigma = weighted_mean(used)
        if len(used) <= 2:
            # przy dwóch nie wiadomo, który zły: zostają oba (flaga inconsistent)
            break
        # względem średniej bez badanego, inaczej zły czujnik z małą sigma przyciąga wynik
        def score(r: Reading) -> float:
            others = [o for o in used if o is not r]
            m, s = weighted_mean(others)
            return abs(r.value - m) / sqrt(r.sigma ** 2 + s ** 2)

        worst = max(used, key=score)
        if score(worst) <= k:
            break
        used = [r for r in used if r is not worst]
        rejected.append(worst)
    return Fused(value, sigma, used, rejected)


def consistent(a: Reading, b: Reading, k: float = 3.0) -> bool:
    return abs(a.value - b.value) <= k * sqrt(a.sigma ** 2 + b.sigma ** 2)


def fuse_unweighted(readings: list[Reading]) -> Fused | None:
    # bez sigma: średnia i s/sqrt(n); przy >= 3 odrzucenie > 5 * MAD
    if not readings:
        return None
    used = list(readings)
    rejected: list[Reading] = []
    if len(used) >= 3:
        values = sorted(r.value for r in used)
        med = median(values)
        mad = median(sorted(abs(v - med) for v in values))
        if mad > 0:
            rejected = [r for r in used if abs(r.value - med) > 5 * 1.4826 * mad]
            used = [r for r in used if r not in rejected]
    n = len(used)
    value = sum(r.value for r in used) / n
    sigma = sqrt(sum((r.value - value) ** 2 for r in used) / (n - 1) / n) if n >= 2 else None
    return Fused(value, sigma, used, rejected)
