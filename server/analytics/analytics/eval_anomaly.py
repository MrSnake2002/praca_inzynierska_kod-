# T9: wstrzyknięte usterki vs detektory (recall, precyzja, F1, czas wykrycia)
# docker compose run --rm -v ./wyniki:/out analytics python -m analytics.eval_anomaly --days 14 --out /out
import argparse
import logging
import random
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from . import consistency
from .anomaly import Point, check_missing, detect
from .anomaly_job import HISTORY, RECOVERY_POINTS
from .eval_common import Reading, connect, load_readings, period, period_args, print_table, write_csv
from .eval_fusion import choose_windows, kalman_fusion
from .eval_fusion import synthetic as synthetic_temperature

log = logging.getLogger("eval_anomaly")

TOLERANCE = timedelta(minutes=10)     # alarm do 10 min po końcu usterki też się liczy
MERGE = timedelta(minutes=10)         # alarmy tej samej metody bliżej niż 10 min to jeden epizod
FAULTS = {
    "skok": {"length": timedelta(minutes=60), "temperature": 4.0, "humidity": 15.0},
    "dryf": {"length": timedelta(hours=6), "temperature": 3.0, "humidity": 10.0},
    "zawieszenie": {"length": timedelta(hours=3)},
    "szum": {"length": timedelta(minutes=60), "temperature": 1.0, "humidity": 4.0},   # odchylenie std.
    "przerwa": {"length": timedelta(minutes=60)},
}
ALL = "dowolna"


def inject(points: list[tuple[datetime, float]], fault: str, windows: list[datetime], quantity: str,
           seed: int = 0) -> list[tuple[datetime, float]]:
    spec = FAULTS[fault]
    rnd = random.Random(seed)
    out, held = [], {}
    for ts, v in points:
        w = next((w for w in windows if w <= ts < w + spec["length"]), None)
        if w is not None:
            if fault == "przerwa":
                continue
            if fault == "skok":
                v = v + spec[quantity]
            elif fault == "dryf":
                v = v + spec[quantity] * (ts - w) / spec["length"]
            elif fault == "szum":
                v = v + rnd.gauss(0, spec[quantity])
            else:
                v = held.setdefault(w, v)
        out.append((ts, v))
    return out


def point_alarms(points: list[tuple[datetime, float]], quantity: str, sigma: float) -> list[tuple[datetime, str]]:
    # jak anomaly_job.scan_series, historia 2 h
    history: deque[Point] = deque()
    baseline = None
    normal = 0
    alarms = []
    for ts, v in points:
        p = Point(ts, v)
        while history and ts - history[0].ts > HISTORY:
            history.popleft()
        found = detect(quantity, p, list(history), sigma_floor=sigma, baseline=baseline)
        alarms += [(ts, a.method) for a in found]
        normal = 0 if found else normal + 1
        if normal >= RECOVERY_POINTS or baseline is None and not found:
            baseline = v
        history.append(p)
    return alarms


def missing_alarms(points: list[tuple[datetime, float]]) -> list[tuple[datetime, str]]:
    # missing: max(15 min, 5 odstępów)
    if len(points) < 20:
        return []
    gaps = [(b[0] - a[0]) for a, b in zip(points, points[1:])]
    min_gap = 5 * median(gaps)
    out = []
    for (t0, _), (t1, _) in zip(points, points[1:]):
        limit = max(timedelta(minutes=15), min_gap)
        if check_missing(t0, t1, min_gap=min_gap):
            out.append((t0 + limit, "missing"))
    return out


def buckets(values: list[tuple[datetime, float]], size: timedelta) -> dict[datetime, float]:
    acc: dict[datetime, list[float]] = {}
    for ts, v in values:
        b = datetime.fromtimestamp(ts.timestamp() // size.total_seconds() * size.total_seconds(), ts.tzinfo)
        acc.setdefault(b, []).append(v)
    return {b: sum(v) / len(v) for b, v in acc.items()}


def drift_alarms(sensor: list[tuple[datetime, float]], fusion: dict[datetime, float], quantity: str,
                 start: datetime, end: datetime) -> list[tuple[datetime, str]]:
    # CUSUM co 10 min jak w consistency_job
    step = consistency.DRIFT_BUCKET
    s10 = buckets(sensor, step)
    f10 = buckets(list(fusion.items()), step)
    out = []
    now = start + consistency.DRIFT_WINDOW + consistency.DRIFT_REFERENCE
    while now <= end:
        lo = now - consistency.DRIFT_WINDOW - consistency.DRIFT_REFERENCE
        s = {t: v for t, v in s10.items() if lo <= t < now}
        f = {t: v for t, v in f10.items() if lo <= t < now}
        if consistency.check_drift(quantity, s, f, now):
            out.append((now, "drift"))
        now += step
    return out


def episodes(alarms: list[tuple[datetime, str]]) -> dict[str, list[tuple[datetime, datetime]]]:
    by_method: dict[str, list[datetime]] = {}
    for ts, m in alarms:
        by_method.setdefault(m, []).append(ts)
    out = {}
    for m, times in by_method.items():
        times.sort()
        eps = [[times[0], times[0]]]
        for t in times[1:]:
            if t - eps[-1][1] <= MERGE:
                eps[-1][1] = t
            else:
                eps.append([t, t])
        out[m] = [tuple(e) for e in eps]
    return out


def run_scenario(args) -> dict:
    # fault=None: przebieg bez usterek
    readings, device, quantity, fault, windows, start, end = args
    sigma = next((s for _, d, _, s in readings if d == device), 0.0)
    points = [(ts, v) for ts, d, v, _ in readings if d == device]
    if fault:
        points = inject(points, fault, windows, quantity, seed=hash((device, fault)) % 1000)
    other = [r for r in readings if r[1] != device] + [(ts, device, v, sigma) for ts, v in points]
    other.sort(key=lambda r: r[0])
    minutes, t = [], start.replace(second=0, microsecond=0)
    while t < end:
        minutes.append(t)
        t += timedelta(minutes=1)
    fusion = kalman_fusion(other, quantity, minutes)
    alarms = point_alarms(points, quantity, sigma) + missing_alarms(points)
    alarms += drift_alarms(points, fusion, quantity, start, end)
    return {"device": device, "fault": fault, "windows": windows, "episodes": episodes(alarms)}


def score(result: dict, length: timedelta) -> dict[str, dict]:
    # plus 'dowolna' metoda
    out = {}
    windows = result["windows"]
    first_hit: dict[datetime, float] = {}
    for m, eps in result["episodes"].items():
        delays = []
        for w in windows:
            # liczy się epizod zaczęty w trakcie usterki (+10 min)
            hit = [s for s, e in eps if w <= s <= w + length + TOLERANCE]
            if hit:
                d = (min(hit) - w).total_seconds() / 60
                delays.append(d)
                first_hit[w] = min(first_hit.get(w, d), d)
        tp = sum(1 for s, e in eps if any(w <= s <= w + length + TOLERANCE for w in windows))
        out[m] = {"windows": len(windows), "detected": len(delays), "delays": delays, "tp": tp, "episodes": len(eps)}
    out[ALL] = {"windows": len(windows), "detected": len(first_hit), "delays": list(first_hit.values()),
                "tp": sum(v["tp"] for v in out.values()), "episodes": sum(v["episodes"] for v in out.values())}
    return out


def evaluate(readings: list[Reading], quantity: str, start: datetime, end: datetime, spacing: timedelta,
             workers: int | None = None) -> tuple[list[list], list[list]]:
    devices = sorted({d for _, d, _, _ in readings})
    days = (end - start).total_seconds() / 86400
    tasks = [(readings, d, quantity, None, [], start, end) for d in devices]
    for fault, spec in FAULTS.items():
        for d in devices:
            if fault == "dryf":
                # kolejny dryf dopiero po wypadnięciu poprzedniego z obu okien 24 h
                span = consistency.DRIFT_WINDOW + consistency.DRIFT_REFERENCE
                w = choose_windows(readings, d, start, end, spec["length"], max(spacing, span + spec["length"]),
                                   warmup=span)
            else:
                w = choose_windows(readings, d, start, end, spec["length"], spacing)
            if w:
                tasks.append((readings, d, quantity, fault, w, start, end))
    with ProcessPoolExecutor(workers) as pool:
        results = list(pool.map(run_scenario, tasks))
    # bez usterek: alarmy/dobę i czas w alarmie
    false_rate: dict[str, int] = {}
    false_time: dict[str, float] = {}
    for r in results:
        if r["fault"] is None:
            for m, eps in r["episodes"].items():
                for key in (m, ALL):
                    false_rate[key] = false_rate.get(key, 0) + len(eps)
                    false_time[key] = false_time.get(key, 0.0) + sum((e - s).total_seconds() for s, e in eps)
    detail, pooled = [], {}
    methods = sorted({m for r in results for m in r["episodes"]} | {ALL})
    for r in results:
        if r["fault"] is None:
            continue
        sc = score(r, FAULTS[r["fault"]]["length"])
        for m in methods:
            s = sc.get(m, {"windows": len(r["windows"]), "detected": 0, "delays": [], "tp": 0, "episodes": 0})
            detail.append([quantity, r["fault"], r["device"], m, s["windows"], s["detected"], s["tp"], s["episodes"],
                           median(s["delays"]) if s["delays"] else None])
            acc = pooled.setdefault((r["fault"], m), {"windows": 0, "detected": 0, "tp": 0, "episodes": 0, "delays": []})
            for k in ("windows", "detected", "tp", "episodes"):
                acc[k] += s[k]
            acc["delays"] += s["delays"]
    summary = []
    for (fault, m), s in sorted(pooled.items()):
        recall = s["detected"] / s["windows"] if s["windows"] else None
        precision = s["tp"] / s["episodes"] if s["episodes"] else None
        f1 = 2 * precision * recall / (precision + recall) if precision and recall else None
        summary.append([quantity, fault, m, s["windows"], s["detected"], recall, precision, f1,
                        median(s["delays"]) if s["delays"] else None, max(s["delays"], default=None),
                        false_rate.get(m, 0) / days / max(len(devices), 1),
                        false_time.get(m, 0.0) / (days * 86400 * max(len(devices), 1))])
    return detail, summary


def synthetic(start: datetime) -> list[Reading]:
    return synthetic_temperature(start, hours=24 * 5)


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="T9: wykrywanie anomalii na danych z wstrzykniętymi usterkami")
    period_args(ap)
    ap.add_argument("--quantity", action="append", help="temperature, humidity (domyślnie obie)")
    ap.add_argument("--spacing-h", type=float, default=24, help="odstęp między oknami usterek [h]")
    ap.add_argument("--workers", type=int, help="liczba procesów (domyślnie liczba rdzeni)")
    ap.add_argument("--synthetic", action="store_true", help="dane syntetyczne zamiast bazy (sprawdzenie skryptu)")
    a = ap.parse_args(argv)
    start, end = period(a)
    quantities = a.quantity or (["temperature"] if a.synthetic else ["temperature", "humidity"])
    detail, summary = [], []
    for q in quantities:
        if a.synthetic:
            readings, end = synthetic(start), start + timedelta(days=5)
        else:
            with connect() as conn:
                readings = load_readings(conn, a.location, q, start, end)
        log.info("%s: %d odczytów z %d czujników", q, len(readings), len({r[1] for r in readings}))
        d, s = evaluate(readings, q, start, end, timedelta(hours=a.spacing_h), a.workers)
        detail += d
        summary += s
    out = Path(a.out)
    write_csv(out / "t9_anomalie_szczegoly.csv", ["wielkosc", "usterka", "czujnik", "metoda", "usterki", "wykryte",
                                                  "epizody_trafne", "epizody", "mediana_czasu_min"], detail)
    cols = ["wielkosc", "usterka", "metoda", "usterki", "wykryte", "recall", "precyzja", "f1",
            "mediana_czasu_min", "max_czasu_min", "alarmy_na_dobe_bez_usterek", "czas_w_alarmie_bez_usterek"]
    write_csv(out / "t9_anomalie.csv", cols, summary)
    print_table("T9: wykrywanie wstrzykniętych usterek", cols, summary)
    print(f"\nPliki: {out / 't9_anomalie.csv'}, {out / 't9_anomalie_szczegoly.csv'}")


if __name__ == "__main__":
    main()
