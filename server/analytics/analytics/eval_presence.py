# T8: fuzja obecności vs ręczny dziennik (CSV od,do; czas lokalny UTC+1)
# docker compose run --rm -v ./wyniki:/out analytics python -m analytics.eval_presence \
#   --log /out/dziennik_obecnosci.csv --start 2026-11-28T07:00+01:00 --end 2026-12-05T07:00+01:00 --out /out
import argparse
import csv
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .eval_common import connect, period_args, print_table, write_csv
from .presence import LIKELIHOOD, PRIOR, Evidence, probability

log = logging.getLogger("eval_presence")

STATES = """
SELECT ts, device_id, quantity, value_bool FROM measurements
WHERE location = %(location)s AND quantity IN ('presence', 'occupancy') AND value_bool IS NOT NULL
  AND ts >= %(start)s - interval '1 hour' AND ts < %(end)s
ORDER BY ts
"""
HOLD = timedelta(minutes=5)   # wynik fuzji (zapisywany co cykl) ważny najwyżej 5 min


def parse_time(text: str, tz: timezone) -> datetime:
    t = datetime.fromisoformat(text.strip())
    return t if t.tzinfo else t.replace(tzinfo=tz)


def read_log(path: Path, tz: timezone) -> list[tuple[datetime, datetime]]:
    with open(path, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("od") and r.get("do")]
    return sorted((parse_time(r["od"], tz), parse_time(r["do"], tz)) for r in rows)


def truth(intervals: list[tuple[datetime, datetime]], minutes: list[datetime]) -> list[bool]:
    out = []
    for m in minutes:
        end = m + timedelta(minutes=1)
        overlap = sum(max(0.0, (min(b, end) - max(a, m)).total_seconds()) for a, b in intervals)
        out.append(overlap >= 30)
    return out


def sensor_minutes(events: list[tuple[datetime, bool]], minutes: list[datetime], hold: timedelta | None = None) -> list[bool | None]:
    # None, gdy brak stanu albo starszy niż hold
    out, i, last = [], 0, None
    for m in minutes:
        end = m + timedelta(minutes=1)
        any_true = False
        while i < len(events) and events[i][0] < end:
            if events[i][0] >= m and events[i][1]:
                any_true = True
            last = events[i]
            i += 1
        if last is None or (hold is not None and end - last[0] > hold):
            out.append(None)
        else:
            out.append(any_true or last[1])
    return out


def confusion(pred: list[bool | None], real: list[bool]) -> dict:
    c = {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "brak": 0}
    for p, r in zip(pred, real):
        if p is None:
            c["brak"] += 1
        else:
            c[("t" if p == r else "f") + ("p" if p else "n")] += 1
    tp, fp, fn, tn = c["tp"], c["fp"], c["fn"], c["tn"]
    c["precyzja"] = tp / (tp + fp) if tp + fp else None
    c["czulosc"] = tp / (tp + fn) if tp + fn else None
    c["fpr"] = fp / (fp + tn) if fp + tn else None
    c["f1"] = 2 * tp / (2 * tp + fp + fn) if tp else None
    c["trafnosc"] = (tp + tn) / (tp + fp + fn + tn) if tp + fp + fn + tn else None
    return c


def likelihood_ratios(c: dict) -> tuple[float | None, float | None]:
    tpr, fpr = c["czulosc"], c["fpr"]
    if tpr is None or fpr is None:
        return None, None
    eps = 1e-3   # bez dzielenia przez zero przy idealnym czujniku
    return tpr / max(fpr, eps), max(1 - tpr, eps) / max(1 - fpr, eps)


def bayes(pir: list[bool | None], radar: list[bool | None], lr: dict[str, tuple[float, float]],
          prior: float = PRIOR) -> list[bool | None]:
    out = []
    saved = dict(LIKELIHOOD)
    try:
        LIKELIHOOD.update(lr)
        for p, r in zip(pir, radar):
            ev = []
            if p is not None:
                ev.append(Evidence("pir", "occupancy", p))
            if r is not None:
                ev.append(Evidence("radar", "presence", r))
            out.append(probability(ev, prior)[0] >= 0.5 if ev else None)
    finally:
        LIKELIHOOD.clear()
        LIKELIHOOD.update(saved)
    return out


def evaluate(rows: list[tuple], intervals: list[tuple[datetime, datetime]], start: datetime, end: datetime,
             location: str) -> tuple[list[list], list[list]]:
    minutes, t = [], start.replace(second=0, microsecond=0)
    while t < end:
        minutes.append(t)
        t += timedelta(minutes=1)
    real = truth(intervals, minutes)
    fusion_id = f"fusion-{location}"
    by = lambda dev_pred: [(ts, v) for ts, dev, q, v in rows if dev_pred(dev, q)]  # noqa: E731
    pir = sensor_minutes(by(lambda d, q: q == "occupancy" and d != fusion_id), minutes)
    radar = sensor_minutes(by(lambda d, q: q == "presence" and d != fusion_id), minutes)
    fused = sensor_minutes(by(lambda d, q: d == fusion_id and q == "presence"), minutes, hold=HOLD)
    both = [None if p is None or r is None else p and r for p, r in zip(pir, radar)]
    anyone = [None if p is None and r is None else bool(p) or bool(r) for p, r in zip(pir, radar)]
    results = {"pir": confusion(pir, real), "radar": confusion(radar, real), "oba": confusion(both, real),
               "dowolny": confusion(anyone, real), "bayes": confusion(fused, real)}
    lr = {"occupancy": likelihood_ratios(results["pir"]), "presence": likelihood_ratios(results["radar"])}
    if all(None not in v for v in lr.values()):
        results["bayes_pir_radar_dane"] = confusion(bayes(pir, radar, lr), real)
    cols = ("tp", "fp", "fn", "tn", "brak", "precyzja", "czulosc", "f1", "trafnosc", "fpr")
    summary = [[m] + [c[k] for k in cols] for m, c in results.items()]
    lr_rows = [["pir (occupancy)", *LIKELIHOOD["occupancy"], *lr["occupancy"]],
               ["radar (presence)", *LIKELIHOOD["presence"], *lr["presence"]]]
    log.info("Minut: %d, zajętych według dziennika: %d", len(minutes), sum(real))
    return summary, lr_rows


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="T8: fuzja obecności a dziennik obecności")
    period_args(ap)
    ap.add_argument("--log", required=True, help="CSV z kolumnami od,do (przedziały obecności)")
    ap.add_argument("--utc-offset", type=float, default=1.0, help="strefa czasów w dzienniku bez strefy (zima: 1)")
    a = ap.parse_args(argv)
    if not (a.start and a.end):
        ap.error("podaj --start i --end: okres, w którym dziennik był prowadzony")
    tz = timezone(timedelta(hours=a.utc_offset))
    start, end = parse_time(a.start, tz), parse_time(a.end, tz)
    intervals = read_log(Path(a.log), tz)
    with connect() as conn:
        rows = conn.execute(STATES, {"location": a.location, "start": start, "end": end}).fetchall()
    summary, lr_rows = evaluate(rows, intervals, start, end, a.location)
    out = Path(a.out)
    cols = ["metoda", "tp", "fp", "fn", "tn", "brak_danych", "precyzja", "czulosc", "f1", "trafnosc", "fpr"]
    write_csv(out / "t8_obecnosc.csv", cols, summary)
    lr_cols = ["czujnik", "LR+ zalozone", "LR- zalozone", "LR+ z danych", "LR- z danych"]
    write_csv(out / "t8_ilorazy.csv", lr_cols, lr_rows)
    print_table("T8: obecność w oknach minutowych", cols, summary)
    print_table("T8: ilorazy wiarygodności (do presence.LIKELIHOOD)", lr_cols, lr_rows)
    print(f"\nPliki: {out / 't8_obecnosc.csv'}, {out / 't8_ilorazy.csv'}")


if __name__ == "__main__":
    main()
