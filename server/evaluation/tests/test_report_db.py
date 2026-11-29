# UWAGA: czyści measurements, anomalies, predictions
import csv
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="brak TEST_DATABASE_URL")

INSERT = """INSERT INTO measurements (ts, ts_ingest, ts_db, location, device_id, sensor_type, quantity, kind,
    value_num, unit, seq, quality_status, quality_flags, uncertainty, adapter, protocol)
    VALUES (%s, %s, %s, 'pokoj', %s, 'x', 'temperature', 'measurement', %s, 'Cel', %s, 'good', %s, 0.5, %s, 't')"""


def read(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_report_on_synthetic_data(tmp_path):
    import psycopg
    from psycopg.rows import dict_row

    from evaluation.report import run

    t0 = datetime(2026, 11, 3, 8, tzinfo=timezone.utc)
    rows = []
    # co 10 s przez 3 h; 9:00-10:00 laptop off: 9:00-9:30 dosłane, 9:30-10:00 utracone
    # seq 5 i 6 zgubione wcześniej
    for i in range(3 * 360):
        ts = t0 + timedelta(seconds=10 * i)
        if i in (5, 6) or t0 + timedelta(minutes=90) <= ts < t0 + timedelta(minutes=120):
            continue
        if t0 + timedelta(minutes=60) <= ts < t0 + timedelta(minutes=90):
            ts_db = t0 + timedelta(minutes=120, seconds=i * 0.01)
        else:
            ts_db = ts + timedelta(milliseconds=300)
        rows.append((ts, ts + timedelta(milliseconds=50), ts_db, "dht22-gpio17", 20.0, i, [], "dht"))
        rows.append((ts, ts, ts + timedelta(seconds=30), "fusion-pokoj", 20.1, 0, ["single_source"], "analytics"))
    with psycopg.connect(DSN, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("TRUNCATE measurements, rejected, adapter_status")
        for table in ("anomalies", "predictions"):
            if conn.execute("SELECT to_regclass(%s) AS t", (table,)).fetchone()["t"]:
                conn.execute(f"TRUNCATE {table}")
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows)
        summary = run(conn, t0, t0 + timedelta(hours=3), tmp_path)

    assert summary.exists()
    lat = read(tmp_path / "opoznienia.csv")
    assert len(lat) == 1 and lat[0]["adapter"] == "dht"
    assert int(lat[0]["dosłane po przerwie"]) == 180
    assert abs(float(lat[0]["razem p50"]) - 0.3) < 1e-6

    (d,) = read(tmp_path / "dostarczenie.csv")
    assert int(d["zgubione"]) == 2 + 180  # seq 5–6 i cała utracona połowa przerwy

    (o,) = read(tmp_path / "przerwy.csv")
    assert int(o["odzyskane rekordy"]) == 180
    assert 29 < float(o["najdłuższa dziura w danych [min]"]) < 31

    (g,) = read(tmp_path / "ciaglosc.csv")
    assert int(g["luki"]) == 1

    (f,) = read(tmp_path / "fuzja.csv")
    assert float(f["jedno źródło"]) == 1.0
    (c,) = read(tmp_path / "czujnik_vs_fuzja.csv")
    assert abs(float(c["średnia różnica"]) + 0.1) < 1e-6
    assert (tmp_path / "opoznienia.png").exists()


def test_report_clocks_and_new_device(tmp_path):
    import psycopg
    from psycopg.rows import dict_row

    from evaluation.report import run

    t0 = datetime(2026, 11, 3, 8, tzinfo=timezone.utc)
    ins = """INSERT INTO measurements (ts, ts_ingest, ts_db, location, device_id, sensor_type, quantity, kind,
        value_num, unit, seq, quality_status, adapter, protocol, raw)
        VALUES (%s, %s, %s, 'pokoj', %s, 'x', %s, 'measurement', 1.0, NULL, %s, 'good', %s, %s, %s)"""
    rows = []
    # Arduino co 5 s, zegar płytki +100 ppm
    for i in range(6 * 720):
        ts = t0 + timedelta(seconds=5 * i)
        millis = int(5000 * i * (1 + 100e-6)) + 1000
        rows.append((ts, ts, ts + timedelta(seconds=0.2), "sen0159-a1", "co2_voltage", i, "serial",
                     "usb-serial-csv", f"A1,{i},{millis},400,900,1"))
    # nowy czujnik od 10:00, laptop 0,5 s za RPi
    for i in range(60):
        ts = t0 + timedelta(hours=2, minutes=i)
        rows.append((ts, ts, ts - timedelta(seconds=0.5), "am2302-gpio5", "temperature", i, "file", "iio", "21.0"))
    with psycopg.connect(DSN, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("TRUNCATE measurements")
        with conn.cursor() as cur:
            cur.executemany(ins, rows)
        run(conn, t0, t0 + timedelta(hours=6), tmp_path)

    (drift,) = read(tmp_path / "dryf_arduino.csv")
    assert abs(float(drift["dryf [ppm]"]) + 100) < 1     # RPi − millis maleje: płytka spieszy się
    first = {x["urządzenie"]: x for x in read(tmp_path / "urzadzenia.csv")}
    assert first["am2302-gpio5"]["pierwszy pomiar"].startswith("2026-11-03 10:00")
    clocks = {x["adapter"]: x for x in read(tmp_path / "zegary.csv")}
    assert int(clocks["file"]["ujemny przesył"]) == 60 and int(clocks["serial"]["ujemny przesył"]) == 0
