# wspólne dla T7-T9, baza tylko do odczytu
import argparse
import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

Reading = tuple[datetime, str, float, float]   # (czas, urządzenie, wartość, sigma)

READINGS = """
SELECT ts, device_id, value_num, uncertainty FROM measurements
WHERE location = %(location)s AND quantity = %(quantity)s AND kind = 'measurement' AND value_num IS NOT NULL
  AND adapter <> 'analytics' AND quality_status <> 'bad' AND ts >= %(start)s AND ts < %(end)s
ORDER BY ts
"""


def period_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--days", type=float, default=14, help="ostatnie N dni (domyślnie 14)")
    ap.add_argument("--start", help="początek, np. 2026-11-03T00:00+01:00 (zamiast --days)")
    ap.add_argument("--end", help="koniec (domyślnie teraz)")
    ap.add_argument("--location", default="pokoj")
    ap.add_argument("--out", default=os.environ.get("REPORT_DIR", "wyniki"), help="katalog wyników")


def period(a: argparse.Namespace) -> tuple[datetime, datetime]:
    end = datetime.fromisoformat(a.end) if a.end else datetime.now(timezone.utc)
    start = datetime.fromisoformat(a.start) if a.start else end - timedelta(days=a.days)
    return start, end


def load_readings(conn, location: str, quantity: str, start: datetime, end: datetime,
                  default_sigma: float = 0.5) -> list[Reading]:
    rows = conn.execute(READINGS, {"location": location, "quantity": quantity, "start": start, "end": end}).fetchall()
    return [(r[0], r[1], float(r[2]), float(r[3]) if r[3] else default_sigma) for r in rows]


def minute(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


def write_csv(path: Path, columns: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(columns)
        for r in rows:
            w.writerow([f"{v:.6g}" if isinstance(v, float) else v for v in r])


def print_table(title: str, columns: list[str], rows: list[list]) -> None:
    print(f"\n## {title}\n")
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for r in rows:
        print("| " + " | ".join(f"{v:.3f}" if isinstance(v, float) else str(v) for v in r) + " |")


def connect():
    import psycopg

    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
