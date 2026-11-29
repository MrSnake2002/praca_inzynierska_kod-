# brak wiersza = w fuzji, wszystkie metody włączone
from dataclasses import dataclass

import psycopg

# ten sam schemat w API
SCHEMA = """
CREATE TABLE IF NOT EXISTS sensor_settings (
    device_id   text        NOT NULL,
    quantity    text        NOT NULL,
    in_fusion   boolean     NOT NULL DEFAULT true,
    anomaly_off text[]      NOT NULL DEFAULT '{}',
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, quantity)
);
"""

SELECT = "SELECT device_id, quantity, in_fusion, anomaly_off FROM sensor_settings"


@dataclass(frozen=True)
class Settings:
    rows: dict[tuple[str, str], tuple[bool, frozenset[str]]]

    def in_fusion(self, device_id: str, quantity: str) -> bool:
        return self.rows.get((device_id, quantity), (True, frozenset()))[0]

    def anomaly_off(self, device_id: str, quantity: str) -> frozenset[str]:
        return self.rows.get((device_id, quantity), (True, frozenset()))[1]


DEFAULT = Settings({})


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA)


def load(conn: psycopg.Connection) -> Settings:
    return Settings({(d, q): (f, frozenset(off or ())) for d, q, f, off in conn.execute(SELECT).fetchall()})
