# UWAGA: czyści measurements
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="brak TEST_DATABASE_URL")

INSERT = """INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind,
    value_num, value_bool, unit, seq, quality_status, uncertainty, adapter, protocol)
    VALUES (%s, %s, 'pokoj', %s, 'x', %s, %s, %s, %s, %s, %s, 'good', %s, 'test', 'test')"""


def test_run_once_writes_fusion_rows():
    import psycopg

    from analytics.main import ensure_schema, run_once

    now = datetime.now(timezone.utc)
    with psycopg.connect(DSN, autocommit=True) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE measurements, fusion_state, sensor_settings")
        rows = [
            (now - timedelta(minutes=1), "dht22-gpio17", "temperature", "measurement", 19.7, None, "Cel", 1, 0.5),
            (now - timedelta(minutes=1), "am2302-gpio5", "temperature", "measurement", 19.7, None, "Cel", 1, 0.5),
            (now - timedelta(minutes=3), "powietrze_aqara", "temperature", "measurement", 20.1, None, "Cel", 1, 0.3),
            (now - timedelta(hours=12), "okno_samjin", "temperature", "measurement", 22.8, None, "Cel", 1, 1.0),
            (now - timedelta(minutes=2), "mmwave_zym100", "presence", "state", None, True, None, 1, None),
            (now - timedelta(minutes=1), "pir_sonoff", "occupancy", "state", None, False, None, 1, None),
            (now - timedelta(minutes=30), "kontaktron-gpio27", "door_closed", "state", None, True, None, 1, None),
            (now - timedelta(minutes=1), "kontaktron-gpio27", "door_closed", "state", None, False, None, 2, None),
        ]
        with conn.cursor() as cur:
            cur.executemany(INSERT, [(r[0], r[0], *r[1:]) for r in rows])
        assert run_once(conn, now) == 4  # temperatura (Kalman) + średnia ważona do porównania + 2 x obecność
        assert run_once(conn, now) == 0  # ten sam cykl drugi raz: bez duplikatów
        fused = dict(conn.execute("SELECT quantity, coalesce(value_num, value_bool::int) FROM measurements "
                                  "WHERE device_id = 'fusion-pokoj'").fetchall())
        assert 19.7 < fused["temperature"] < 20.1  # bez nieaktualnego czujnika okna (22.8)
        assert fused["presence"] == 1
        assert fused["presence_probability"] > 80  # radar + zmiana drzwi, PIR słabo przeciw
        raw = conn.execute("SELECT raw FROM measurements WHERE device_id = 'fusion-pokoj' "
                           "AND quantity = 'presence'").fetchone()[0]
        assert "kontaktron-gpio27:door_change" in raw


def test_sealed_room_in_db_cycle():
    import psycopg

    from analytics.main import ensure_schema, run_once

    now = datetime.now(timezone.utc)
    with psycopg.connect(DSN, autocommit=True) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE measurements, fusion_state, sensor_settings")
        rows = [
            (now - timedelta(minutes=30), "kontaktron-gpio27", "door_closed", "state", None, False, None, 1, None),
            (now - timedelta(minutes=20), "kontaktron-gpio27", "door_closed", "state", None, True, None, 2, None),
            (now - timedelta(minutes=10), "mmwave_zym100", "presence", "state", None, True, None, 1, None),
            (now - timedelta(minutes=1), "mmwave_zym100", "presence", "state", None, False, None, 2, None),
            (now - timedelta(minutes=1), "pir_sonoff", "occupancy", "state", None, False, None, 1, None),
        ]
        with conn.cursor() as cur:
            cur.executemany(INSERT, [(r[0], r[0], *r[1:]) for r in rows])
        run_once(conn, now)
        presence, raw = conn.execute("SELECT value_bool, raw FROM measurements WHERE device_id = 'fusion-pokoj' "
                                     "AND quantity = 'presence'").fetchone()
        assert presence is True
        assert "kontaktron-gpio27:sealed_occupied" in raw


def test_ventilation_in_db_cycle():
    import psycopg

    from analytics.main import ensure_schema, run_once

    now = datetime.now(timezone.utc)
    with psycopg.connect(DSN, autocommit=True) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE measurements, fusion_state, sensor_settings")
        rows = [(now - timedelta(minutes=15 - i), "sen0159-a1", "co2", "measurement", 800.0 + 10 * i, None, "ppm", i, 50.0)
                for i in range(15)]
        rows += [
            (now - timedelta(minutes=1), "dht22-gpio17", "humidity", "measurement", 50.0, None, "%", 1, 2.0),
            (now - timedelta(minutes=2), "mmwave_zym100", "presence", "state", None, True, None, 1, None),
            (now - timedelta(minutes=3), "okno_samjin", "contact_closed", "state", None, True, None, 1, None),
        ]
        with conn.cursor() as cur:
            cur.executemany(INSERT, [(r[0], r[0], *r[1:]) for r in rows])
        run_once(conn, now)
        fused = dict(conn.execute("SELECT quantity, value_num FROM measurements WHERE device_id = 'fusion-pokoj' "
                                  "AND quantity LIKE ANY(ARRAY['ventilation%', 'co2_minutes%'])").fetchall())
        assert fused["ventilation_state"] == 0           # CO2 940 ppm: jeszcze ok
        assert fused["ventilation_need"] == pytest.approx(23.3)
        assert fused["co2_minutes_to_limit"] == pytest.approx(6.0, abs=0.5)   # rośnie 10 ppm/min


def test_forecast_job_writes_and_scores():
    import psycopg

    from analytics import forecast_job

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    with psycopg.connect(DSN, autocommit=True) as conn:
        forecast_job.ensure_schema(conn)
        conn.execute("TRUNCATE measurements, predictions")
        fused = [(now - timedelta(minutes=m), "fusion-pokoj", "temperature", "measurement", 20.0 + 0.01 * (180 - m),
                  None, "Cel", 180 - m, 0.2) for m in range(180, -1, -1)]
        with conn.cursor() as cur:
            cur.executemany(INSERT.replace("'test', 'test'", "'analytics', 'internal'").replace("'x'", "'fusion'"),
                            [(r[0], r[0], *r[1:]) for r in fused])
        made_15_min_ago = now - timedelta(minutes=15)
        # prognoza sprzed 15 min (na danych do tamtej chwili), potem ocena teraz
        assert forecast_job.run_once(conn, made_15_min_ago) == 9      # 3 metody x 3 horyzonty
        forecast_job.run_once(conn, now)
        scored = conn.execute("SELECT method, value, actual FROM predictions WHERE made_at = %s AND horizon_min = 15",
                              (made_15_min_ago,)).fetchall()
        assert len(scored) == 3 and all(actual is not None for _, _, actual in scored)
        errors = {m: abs(v - a) for m, v, a in scored}
        assert errors["linear"] < errors["naive"]  # przy stałym trendzie


def test_anomaly_episode_filters_reading_before_fusion():
    # odczyt z epizodu anomalii pomijany w fuzji
    import psycopg

    from analytics.anomaly_job import ensure_schema as anomaly_schema
    from analytics.main import ensure_schema, run_once

    now = datetime.now(timezone.utc)
    with psycopg.connect(DSN, autocommit=True) as conn:
        anomaly_schema(conn)
        ensure_schema(conn)
        conn.execute("TRUNCATE measurements, fusion_state, sensor_settings, anomalies")
        rows = [
            (now - timedelta(minutes=2), "am2302-gpio5", "temperature", "measurement", 20.0, None, "Cel", 1, 0.5),
            (now - timedelta(minutes=2), "powietrze_aqara", "temperature", "measurement", 20.2, None, "Cel", 1, 0.3),
            (now - timedelta(minutes=1), "dht22-gpio17", "temperature", "measurement", 27.0, None, "Cel", 1, 0.5),
        ]
        with conn.cursor() as cur:
            cur.executemany(INSERT, [(r[0], r[0], *r[1:]) for r in rows])
        conn.execute("""INSERT INTO anomalies (ts, ts_end, location, device_id, quantity, value, method, score,
                        threshold, detail) VALUES (%s, %s, 'pokoj', 'dht22-gpio17', 'temperature', 27.0, 'spike',
                        7.0, 2.0, 'test')""", (now - timedelta(minutes=1), now - timedelta(minutes=1)))
        run_once(conn, now)
        fused = conn.execute("SELECT device_id, value_num, quality_flags, raw FROM measurements "
                             "WHERE quantity = 'temperature' AND adapter = 'analytics'").fetchall()
        by_device = {d: (v, f, raw) for d, v, f, raw in fused}
        value, flags, raw = by_device["fusion-pokoj"]
        assert 20.0 <= value <= 20.2                       # 27 °C z DHT22 pominięte
        assert "anomaly:dht22-gpio17" in flags
        assert '"anomaly_filtered": 1' in raw
        assert "anomaly:dht22-gpio17" in by_device["srednia-pokoj"][1]


def test_consistency_job_records_and_extends_episodes():
    # bateria + CO2 w pustym pokoju, potem przedłużenie
    import psycopg

    from analytics import consistency_job
    from analytics.anomaly_job import ensure_schema as anomaly_schema

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with psycopg.connect(DSN, autocommit=True) as conn:
        anomaly_schema(conn)
        conn.execute("TRUNCATE measurements, anomalies")
        rows = [(now - timedelta(hours=2), "pir_sonoff", "battery", "measurement", 12.0, None, "%", 1, None),
                (now - timedelta(hours=3), "kontaktron-gpio27", "door_closed", "state", None, True, None, 1, None),
                (now - timedelta(hours=3), "okno_samjin", "contact_closed", "state", None, True, None, 1, None)]
        rows += [(now - timedelta(minutes=m), "sen0159-a1", "co2", "measurement", 450 + 8 * (30 - m), None, "ppm",
                  100 + m, None) for m in range(29, 0, -1)]
        with conn.cursor() as cur:
            cur.executemany(INSERT, [(r[0], r[0], *r[1:]) for r in rows])
            cur.executemany("""INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity,
                kind, value_bool, seq, quality_status, adapter, protocol) VALUES (%s, %s, 'pokoj', 'fusion-pokoj',
                'fusion', 'presence', 'state', false, %s, 'good', 'analytics', 'internal')""",
                            [(now - timedelta(minutes=m), now - timedelta(minutes=m), m) for m in range(29, 0, -1)])
        assert consistency_job.run_once(conn, now) == 2
        assert consistency_job.run_once(conn, now + timedelta(minutes=1)) == 0     # przedłużenie, nie nowy wpis
        got = {(d, q, m): (ts, end) for d, q, m, ts, end in conn.execute(
            "SELECT device_id, quantity, method, ts, ts_end FROM anomalies").fetchall()}
        assert set(got) == {("pir_sonoff", "battery", "battery"), ("sen0159-a1", "co2", "consistency")}
        start, end = got[("sen0159-a1", "co2", "consistency")]
        assert start <= now - timedelta(minutes=25) and end == now + timedelta(minutes=1)
