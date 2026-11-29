# T7: błąd fuzji z usterką względem tej samej metody bez usterki
# docker compose run --rm -v ./wyniki:/out analytics python -m analytics.eval_fusion --days 14 --out /out
import argparse
import logging
import random
from bisect import bisect_left
from datetime import datetime, timedelta
from math import sin, sqrt
from pathlib import Path
from statistics import mean, median

from . import kalman
from .eval_common import Reading, connect, load_readings, minute, period, period_args, print_table, write_csv
from .fusion import Reading as FReading
from .fusion import fuse, weighted_mean

log = logging.getLogger("eval_fusion")

METHODS = ("srednia", "mediana", "wazona", "odrzucanie", "kalman")
FRESH = timedelta(minutes=10)
# (długość okna, parametry)
FAULTS = {
    "skok": {"length": timedelta(minutes=60), "temperature": 4.0, "humidity": 15.0},
    "dryf": {"length": timedelta(hours=6), "temperature": 3.0, "humidity": 10.0},   # liniowo do tej wartości
    "zawieszenie": {"length": timedelta(hours=3)},
}


def inject(readings: list[Reading], device: str, fault: str, windows: list[datetime], quantity: str) -> list[Reading]:
    # kopia z usterką w każdym oknie
    length = FAULTS[fault]["length"]
    out: list[Reading] = []
    held: dict[datetime, float] = {}
    for ts, dev, v, s in readings:
        if dev == device:
            w = next((w for w in windows if w <= ts < w + length), None)
            if w is not None:
                if fault == "skok":
                    v = v + FAULTS[fault][quantity]
                elif fault == "dryf":
                    v = v + FAULTS[fault][quantity] * (ts - w) / length
                else:  # zawieszenie: wartość z początku okna
                    v = held.setdefault(w, v)
        out.append((ts, dev, v, s))
    return out


def grid_fusion(readings: list[Reading], minutes: list[datetime]) -> dict[str, dict[datetime, float]]:
    # stan czujników na koniec minuty
    res = {m: {} for m in METHODS if m != "kalman"}
    last: dict[str, tuple[datetime, float, float]] = {}
    i = 0
    for t in minutes:
        end = t + timedelta(minutes=1)
        while i < len(readings) and readings[i][0] < end:
            ts, dev, v, s = readings[i]
            last[dev] = (ts, v, s)
            i += 1
        fresh = [FReading(d, v, s) for d, (ts, v, s) in last.items() if end - ts <= FRESH]
        if not fresh:
            continue
        values = [r.value for r in fresh]
        res["srednia"][t] = mean(values)
        res["mediana"][t] = median(values)
        res["wazona"][t] = weighted_mean(fresh)[0]
        f = fuse(fresh)
        if f:
            res["odrzucanie"][t] = f.value
    return res


def kalman_fusion(readings: list[Reading], quantity: str, minutes: list[datetime]) -> dict[datetime, float]:
    # stan na koniec każdej minuty
    out: dict[datetime, float] = {}
    state = None
    i = 0
    for t in minutes:
        end = t + timedelta(minutes=1)
        j = i
        while j < len(readings) and readings[j][0] < end:
            j += 1
        if j > i:
            r = kalman.run(state, readings[i:j], quantity)
            state = r.state if r else state
            i = j
        if state is not None and end - state.t <= FRESH:
            out[t] = state.x
    return out


def fuse_all(readings: list[Reading], quantity: str, minutes: list[datetime]) -> dict[str, dict[datetime, float]]:
    res = grid_fusion(readings, minutes)
    res["kalman"] = kalman_fusion(readings, quantity, minutes)
    return res


def choose_windows(readings: list[Reading], device: str, start: datetime, end: datetime, length: timedelta,
                   spacing: timedelta, warmup: timedelta = timedelta(hours=3)) -> list[datetime]:
    # okna z pełnymi danymi (>= 5 odczytów)
    times = [ts for ts, dev, _, _ in readings if dev == device]
    windows = []
    w = minute(start + warmup)
    while w + length <= end:
        lo, hi = bisect_left(times, w), bisect_left(times, w + length)
        if hi - lo >= 5 and times[lo] - w < timedelta(minutes=15) and w + length - times[hi - 1] < timedelta(minutes=15):
            windows.append(w)
        w += spacing
    return windows


def errors(clean: dict[datetime, float], faulty: dict[datetime, float], windows: list[datetime],
           length: timedelta) -> list[float]:
    out = []
    for w in windows:
        t = w
        while t < w + length:
            if t in clean and t in faulty:
                out.append(faulty[t] - clean[t])
            t += timedelta(minutes=1)
    return out


def rmse(e: list[float]) -> float | None:
    return sqrt(sum(x * x for x in e) / len(e)) if e else None


def evaluate(readings: list[Reading], quantity: str, start: datetime, end: datetime,
             spacing: timedelta = timedelta(hours=8)) -> tuple[list[list], list[list]]:
    # -> (szczegóły, zbiorczo)
    minutes = []
    t = minute(start)
    while t < end:
        minutes.append(t)
        t += timedelta(minutes=1)
    clean = fuse_all(readings, quantity, minutes)
    devices = sorted({dev for _, dev, _, _ in readings})
    detail, pooled = [], {}
    for fault, spec in FAULTS.items():
        for device in devices:
            windows = choose_windows(readings, device, start, end, spec["length"], spacing)
            if not windows:
                log.info("%s/%s: brak okien z danymi", device, fault)
                continue
            window_minutes = sorted({w + timedelta(minutes=k) for w in windows
                                     for k in range(int(spec["length"].total_seconds() // 60))})
            faulty_readings = inject(readings, device, fault, windows, quantity)
            # Kalman musi przejść cały okres (ma stan)
            faulty = grid_fusion(faulty_readings, window_minutes)
            faulty["kalman"] = kalman_fusion(faulty_readings, quantity, minutes)
            for m in METHODS:
                e = errors(clean[m], faulty[m], windows, spec["length"])
                pooled.setdefault((fault, m), []).extend(e)
                detail.append([quantity, fault, device, m, len(windows), len(e), rmse(e),
                               max((abs(x) for x in e), default=None)])
            log.info("%s/%s: %d okien", device, fault, len(windows))
    summary = [[quantity, fault, m, len(e), rmse(e), max((abs(x) for x in e), default=None)]
               for (fault, m), e in pooled.items()]
    return detail, summary


def synthetic(start: datetime, hours: int = 48, seed: int = 1) -> list[Reading]:
    # dane syntetyczne do testów
    rnd = random.Random(seed)
    sensors = [("dht22-gpio17", 0.5, 10, -0.2), ("am2302-gpio5", 0.5, 10, 0.1),
               ("powietrze_aqara", 0.3, 300, 0.0), ("okno_samjin", 1.0, 300, 0.6)]
    out = []
    for dev, sigma, period_s, offset in sensors:
        t = start
        while t < start + timedelta(hours=hours):
            true = 21 + 1.5 * sin((t - start).total_seconds() / 86400 * 6.283)
            out.append((t, dev, round(true + offset + rnd.gauss(0, 0.05), 2), sigma))
            t += timedelta(seconds=period_s)
    return sorted(out)


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="T7: fuzja przy wstrzykniętej awarii jednego czujnika")
    period_args(ap)
    ap.add_argument("--quantity", action="append", help="temperature (domyślnie) i/lub humidity")
    ap.add_argument("--spacing-h", type=float, default=8, help="odstęp między oknami usterek [h]")
    ap.add_argument("--synthetic", action="store_true", help="dane syntetyczne zamiast bazy (sprawdzenie skryptu)")
    a = ap.parse_args(argv)
    start, end = period(a)
    quantities = a.quantity or ["temperature"]
    detail, summary = [], []
    for q in quantities:
        if a.synthetic:
            readings = synthetic(start)
            end = start + timedelta(hours=48)
        else:
            with connect() as conn:
                readings = load_readings(conn, a.location, q, start, end)
        log.info("%s: %d odczytów z %d czujników", q, len(readings), len({r[1] for r in readings}))
        d, s = evaluate(readings, q, start, end, timedelta(hours=a.spacing_h))
        detail += d
        summary += s
    out = Path(a.out)
    write_csv(out / "t7_fuzja_szczegoly.csv",
              ["wielkosc", "usterka", "czujnik", "metoda", "okna", "minuty", "rmse", "max_blad"], detail)
    write_csv(out / "t7_fuzja.csv", ["wielkosc", "usterka", "metoda", "minuty", "rmse", "max_blad"], summary)
    print_table("T7: RMSE względem tej samej metody bez usterki (wszystkie czujniki razem)",
                ["wielkość", "usterka", "metoda", "minuty", "RMSE", "maks. błąd"], summary)
    print(f"\nPliki: {out / 't7_fuzja.csv'}, {out / 't7_fuzja_szczegoly.csv'}")


if __name__ == "__main__":
    main()
