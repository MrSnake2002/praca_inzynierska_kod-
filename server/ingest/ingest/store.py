import logging
import time

import psycopg

log = logging.getLogger(__name__)

INSERT_MEASUREMENT = """
INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind,
    value_num, value_bool, value_text, unit, seq, quality_status, quality_flags, uncertainty,
    adapter, protocol, raw)
VALUES (%(ts)s, %(ts_ingest)s, %(location)s, %(device_id)s, %(sensor_type)s, %(quantity)s, %(kind)s,
    %(value_num)s, %(value_bool)s, %(value_text)s, %(unit)s, %(seq)s, %(quality_status)s,
    %(quality_flags)s, %(uncertainty)s, %(adapter)s, %(protocol)s, %(raw)s)
ON CONFLICT DO NOTHING
"""


class Store:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.conn: psycopg.Connection | None = None

    def _connect(self) -> psycopg.Connection:
        if self.conn is None or self.conn.closed:
            self.conn = psycopg.connect(self.dsn, autocommit=True)
            log.info("Połączono z bazą")
        return self.conn

    def _execute(self, sql: str, params: dict) -> bool:
        # do skutku: PUBACK dopiero po zapisie
        delay = 1.0
        while True:
            try:
                cur = self._connect().execute(sql, params)
                return cur.rowcount == 1
            except psycopg.OperationalError as e:
                log.warning("Baza niedostępna (%s), ponowna próba za %.0f s", e, delay)
                self.conn = None
                time.sleep(delay)
                delay = min(delay * 2, 30)

    def insert_measurement(self, row: dict) -> bool:
        # False = duplikat
        return self._execute(INSERT_MEASUREMENT, row)

    def insert_rejected(self, topic: str, payload: bytes, error: str) -> None:
        self._execute("INSERT INTO rejected (topic, payload, error) VALUES (%(t)s, %(p)s, %(e)s)",
                      {"t": topic, "p": payload.decode("utf-8", errors="replace"), "e": error})

    def insert_status(self, location: str, adapter: str, state: str) -> None:
        self._execute("INSERT INTO adapter_status (location, adapter, state) VALUES (%(l)s, %(a)s, %(s)s)",
                      {"l": location, "a": adapter, "s": state})
