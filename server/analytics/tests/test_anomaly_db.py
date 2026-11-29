# UWAGA: czyści measurements i anomalies
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="brak TEST_DATABASE_URL")

INSERT = """INSERT INTO measurements (ts, ts_ingest, ts_db, location, device_id, sensor_type, quantity, kind,
    value_num, unit, seq, quality_status, uncertainty, adapter, protocol)
    VALUES (%s, %s, %s, 'pokoj', %s, 'x', %s, 'measurement', %s, 'Cel', %s, 'good', 0.5, 'test', 'test')"""


def test_anomaly_job_detects_and_is_idempotent():
    import psycopg

    from analytics import anomaly_job

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with psycopg.connect(DSN, autocommit=True) as conn:
        anomaly_job.ensure_schema(conn)
        conn.execute("TRUNCATE measurements, anomalies")
        rows = []
        for i in range(120):  # ostatnie 20 min co 10 s, z jednym skokiem 2 min temu
            ts = now - timedelta(seconds=10 * (120 - i))
            value = 35.0 if i == 108 else 20.0 + 0.1 * (i % 3)
            rows.append((ts, ts, ts, "dht22-gpio17", "temperature", value, i))
        for i in range(60):  # czujnik, który zamilkł 40 min temu
            ts = now - timedelta(minutes=40, seconds=10 * (60 - i))
            rows.append((ts, ts, ts, "am2302-gpio5", "temperature", 20.0 + 0.1 * (i % 2), i))
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows)
        since = now - timedelta(minutes=5)
        assert anomaly_job.run_once(conn, since, now) == 3       # spike + zscore + missing
        assert anomaly_job.run_once(conn, since, now) == 0       # ponowne sprawdzenie bez duplikatów
        found = sorted(conn.execute("SELECT device_id, method FROM anomalies").fetchall())
        assert found == [("am2302-gpio5", "missing"), ("dht22-gpio17", "spike"), ("dht22-gpio17", "zscore")]


def test_sustained_anomaly_is_one_episode():
    import psycopg

    from analytics import anomaly_job

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with psycopg.connect(DSN, autocommit=True) as conn:
        anomaly_job.ensure_schema(conn)
        conn.execute("TRUNCATE measurements, anomalies")
        rows = []
        for i in range(120):  # 20 min co 10 s; od 3 min przed końcem czujnik ogrzany do 30 °C
            ts = now - timedelta(seconds=10 * (120 - i))
            value = 30.0 + 0.1 * (i % 2) if i >= 102 else 20.0 + 0.1 * (i % 3)
            rows.append((ts, ts, ts, "am2302-gpio5", "temperature", value, i))
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows[:110])
        anomaly_job.run_once(conn, now - timedelta(minutes=5), now)
        with conn.cursor() as cur:  # kolejny cykl: dalsze odczyty z ogrzanego czujnika
            cur.executemany(INSERT, [(r[0], r[1], now + timedelta(seconds=1), *r[3:]) for r in rows[110:]])
        anomaly_job.run_once(conn, now, now + timedelta(minutes=1))
        episodes = conn.execute("SELECT method, ts, ts_end FROM anomalies ORDER BY method").fetchall()
        assert [e[0] for e in episodes] == ["spike", "zscore"]
        zscore = episodes[1]
        assert zscore[2] == rows[-1][0]  # epizod trwa do ostatniego odczytu
