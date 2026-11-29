# odczyty z epizodów anomalii nie wchodzą do fuzji (a więc i do prognoz)
# ANOMALY_FILTER_METHODS puste = filtr wyłączony
import os
from dataclasses import dataclass, field
from datetime import datetime

FILTER_METHODS = tuple(m.strip() for m in os.environ.get(
    "ANOMALY_FILTER_METHODS", "range,spike,zscore,stuck,drift,consistency").split(",") if m.strip())

EPISODES = """
SELECT device_id, quantity, ts, coalesce(ts_end, ts) AS ts_end FROM anomalies
WHERE location = %(location)s AND method = ANY(%(methods)s) AND coalesce(ts_end, ts) >= %(since)s
"""


@dataclass
class Flagged:
    # (urządzenie, wielkość) -> [(początek, koniec)]
    episodes: dict[tuple[str, str], list[tuple[datetime, datetime]]] = field(default_factory=dict)

    def add(self, device_id: str, quantity: str, start: datetime, end: datetime) -> None:
        self.episodes.setdefault((device_id, quantity), []).append((start, end))

    def is_flagged(self, device_id: str, quantity: str, ts: datetime) -> bool:
        return any(start <= ts <= end for start, end in self.episodes.get((device_id, quantity), ()))

    def split(self, rows: list[dict], quantity: str | None = None) -> tuple[list[dict], list[dict]]:
        # -> (przepuszczone, odrzucone)
        kept, dropped = [], []
        for r in rows:
            q = quantity or r["quantity"]
            (dropped if self.is_flagged(r["device_id"], q, r["ts"]) else kept).append(r)
        return kept, dropped


def load(conn, location: str, since: datetime, methods: tuple[str, ...] = FILTER_METHODS) -> Flagged:
    flagged = Flagged()
    if not methods:
        return flagged
    for device_id, quantity, start, end in conn.execute(
            EPISODES, {"location": location, "methods": list(methods), "since": since}).fetchall():
        flagged.add(device_id, quantity, start, end)
    return flagged


def flags(dropped: list[dict]) -> list[str]:
    # anomaly:<urządzenie> dla odrzuconych
    return [f"anomaly:{d}" for d in sorted({r["device_id"] for r in dropped})]
