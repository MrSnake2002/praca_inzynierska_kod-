# wymaga TEST_DATABASE_URL; UWAGA: czyści measurements, adapter_status, rejected
import os
from datetime import datetime, timedelta, timezone

import pytest

from api.main import value_of

DSN = os.environ.get("TEST_DATABASE_URL")


def test_value_of_picks_filled_column():
    assert value_of({"value_num": 21.5, "value_bool": None, "value_text": None}) == 21.5
    assert value_of({"value_num": None, "value_bool": False, "value_text": None}) is False
    assert value_of({"value_num": None, "value_bool": None, "value_text": "ok"}) == "ok"
    assert value_of({"value_num": None, "value_bool": None, "value_text": None}) is None


db = pytest.mark.skipif(not DSN, reason="brak TEST_DATABASE_URL")
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def row(device_id, quantity, ts, seq, *, num=None, bool_=None, kind="measurement", unit=None):
    return (ts, ts, "pokoj", device_id, device_id.split("-")[0].upper(), quantity, kind, num, bool_, None,
            unit, seq, "good", [], 0.5, "test", "test", None)


@pytest.fixture(scope="module")
def client():
    import psycopg
    from fastapi.testclient import TestClient

    os.environ["DATABASE_URL"] = DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE measurements, adapter_status, rejected")
        rows = [row("dht22-gpio17", "temperature", NOW - timedelta(minutes=m), m, num=20.0 + m, unit="Cel")
                for m in range(10)]
        rows += [row("kontaktron-gpio27", "door_closed", NOW - timedelta(minutes=5), 1, bool_=False, kind="state"),
                 row("kontaktron-gpio27", "door_closed", NOW - timedelta(minutes=1), 2, bool_=True, kind="state"),
                 row("dht22-gpio17", "temperature", NOW - timedelta(days=30), 99, num=5.0, unit="Cel")]
        with conn.cursor() as cur:
            cur.executemany("""INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity,
                kind, value_num, value_bool, value_text, unit, seq, quality_status, quality_flags, uncertainty,
                adapter, protocol, raw) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", rows)
            cur.execute("INSERT INTO adapter_status (ts, location, adapter, state) VALUES "
                        "(now() - interval '1 hour', 'pokoj', 'dht-adapter', 'offline'), "
                        "(now(), 'pokoj', 'dht-adapter', 'online')")
            cur.execute("CREATE TABLE IF NOT EXISTS anomalies (ts timestamptz NOT NULL, detected_at timestamptz "
                        "NOT NULL DEFAULT now(), location text NOT NULL, device_id text NOT NULL, quantity text NOT NULL, "
                        "value double precision, method text NOT NULL, score double precision NOT NULL, "
                        "threshold double precision NOT NULL, detail text, UNIQUE (device_id, quantity, ts, method))")
            cur.execute("ALTER TABLE anomalies ADD COLUMN IF NOT EXISTS ts_end timestamptz")
            cur.execute("TRUNCATE anomalies")
            cur.execute("INSERT INTO anomalies (ts, location, device_id, quantity, value, method, score, threshold) "
                        "VALUES (now() - interval '5 minutes', 'pokoj', 'dht22-gpio17', 'temperature', 35, 'spike', 9, 2)")
            cur.execute("CREATE TABLE IF NOT EXISTS predictions (made_at timestamptz NOT NULL, target_ts timestamptz "
                        "NOT NULL, horizon_min integer NOT NULL, device_id text NOT NULL, quantity text NOT NULL, "
                        "method text NOT NULL, value double precision NOT NULL, lower double precision NOT NULL, "
                        "upper double precision NOT NULL, actual double precision, "
                        "UNIQUE (device_id, quantity, method, made_at, horizon_min))")
            cur.execute("TRUNCATE predictions")
            for made, actual in ((NOW - timedelta(minutes=30), 20.5), (NOW, None)):
                for method, value in (("naive", 20.0), ("holt", 20.4)):
                    cur.execute("INSERT INTO predictions VALUES (%s, %s, 15, 'fusion-pokoj', 'temperature', %s, %s, "
                                "%s, %s, %s)", (made, made + timedelta(minutes=15), method, value, value - 0.3,
                                                value + 0.3, actual))
            cur.execute("INSERT INTO rejected (topic, payload, error) VALUES ('iot/v1/x', 'zle', 'to nie jest JSON')")
    from api.main import app
    with TestClient(app) as c:
        yield c


@db
def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


@db
def test_devices(client):
    devices = {d["device_id"]: d for d in client.get("/api/devices").json()}
    assert set(devices) == {"dht22-gpio17", "kontaktron-gpio27"}
    assert devices["dht22-gpio17"]["quantities"][0]["unit"] == "Cel"


@db
def test_latest(client):
    latest = {(r["device_id"], r["quantity"]): r for r in client.get("/api/latest").json()}
    assert latest[("dht22-gpio17", "temperature")]["value"] == 20.0
    assert latest[("kontaktron-gpio27", "door_closed")]["value"] is True
    only = client.get("/api/latest", params={"device_id": "kontaktron-gpio27"}).json()
    assert [r["device_id"] for r in only] == ["kontaktron-gpio27"]


@db
def test_series_raw(client):
    body = client.get("/api/series", params={"device_id": "dht22-gpio17", "quantity": "temperature"}).json()
    values = [p["value"] for p in body["points"]]
    assert values == [29.0 - i for i in range(10)]  # rosnąco w czasie, bez punktu sprzed 30 dni


@db
def test_series_bucket(client):
    start = (NOW - timedelta(hours=1)).isoformat()
    body = client.get("/api/series", params={"device_id": "dht22-gpio17", "quantity": "temperature",
                                             "bucket": "1h", "start": start}).json()
    assert sum(p["n"] for p in body["points"]) == 10
    assert min(p["min"] for p in body["points"]) == 20.0


@db
def test_series_bool_bucket_is_fraction(client):
    body = client.get("/api/series", params={"device_id": "kontaktron-gpio27", "quantity": "door_closed",
                                             "bucket": "1d"}).json()
    assert sum(p["n"] for p in body["points"]) == 2


@db
def test_series_validation(client):
    params = {"device_id": "dht22-gpio17", "quantity": "temperature"}
    assert client.get("/api/series", params=params | {"bucket": "7m"}).status_code == 422
    assert client.get("/api/series", params=params | {"start": NOW.isoformat(),
                                                      "end": (NOW - timedelta(hours=1)).isoformat()}).status_code == 422


@db
def test_events(client):
    events = client.get("/api/events").json()
    assert [e["value"] for e in events] == [True, False]  # od najnowszego


@db
def test_adapters_latest_state(client):
    assert [(a["adapter"], a["state"]) for a in client.get("/api/adapters").json()] == [("dht-adapter", "online")]


@db
def test_rejected(client):
    assert client.get("/api/rejected").json()[0]["error"] == "to nie jest JSON"


@db
def test_anomalies(client):
    rows = client.get("/api/anomalies", params={"device_id": "dht22-gpio17"}).json()
    assert [(r["method"], r["value"]) for r in rows] == [("spike", 35.0)]
    assert rows[0]["ts_end"] == rows[0]["ts"]  # brak ts_end = epizod jednego odczytu
    assert client.get("/api/anomalies", params={"device_id": "inny"}).json() == []


@db
def test_predictions_latest_set(client):
    rows = client.get("/api/predictions", params={"device_id": "fusion-pokoj", "quantity": "temperature"}).json()
    assert sorted(r["method"] for r in rows) == ["holt", "naive"]
    assert all(r["made_at"].startswith(NOW.isoformat()[:16]) for r in rows)


@db
def test_prediction_accuracy(client):
    rows = client.get("/api/predictions/accuracy", params={"device_id": "fusion-pokoj", "quantity": "temperature"}).json()
    acc = {r["method"]: r for r in rows}
    assert round(acc["holt"]["mae"], 3) == 0.1 and acc["holt"]["coverage"] == 1.0
    assert round(acc["naive"]["mae"], 3) == 0.5 and acc["naive"]["coverage"] == 0.0


@db
def test_settings_roundtrip(client):
    r = client.put("/api/settings/okno_samjin/temperature", json={"in_fusion": False, "anomaly_off": ["zscore"]})
    assert r.status_code == 200
    rows = client.get("/api/settings").json()
    assert {"device_id": "okno_samjin", "quantity": "temperature", "in_fusion": False,
            "anomaly_off": ["zscore"]} in rows
    client.put("/api/settings/okno_samjin/temperature", json={"in_fusion": True, "anomaly_off": []})
    assert all(r["device_id"] != "okno_samjin" for r in client.get("/api/settings").json())
    assert client.put("/api/settings/x/y", json={"anomaly_off": ["nie-ma"]}).status_code == 422


@db
def test_control_manual_command_and_rules(client):
    import psycopg
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE commands, control_rules")
        conn.execute("INSERT INTO commands (location, actuator, action, source, rule, mode, reason, status) VALUES "
                     "('pokoj', 'wentylator', 'on', 'auto', 'co2_ventilation', 'reactive', 'cień', 'shadow')")
    r = client.post("/api/commands", json={"location": "pokoj", "actuator": "wentylator", "action": "on"})
    assert r.status_code == 201 and r.json()["status"] == "pending" and r.json()["source"] == "manual"
    assert client.post("/api/commands", json={"location": "pokoj", "actuator": "x", "action": "on"}).status_code == 422
    assert client.post("/api/commands", json={"location": "pokoj", "actuator": "wentylator",
                                              "action": "toggle"}).status_code == 422
    with psycopg.connect(DSN, autocommit=True) as conn:   # ingest: wysłane i potwierdzone przez symulator
        conn.execute("UPDATE commands SET status = 'acked', ack_ts = now(), ack_state = 'on' WHERE source = 'manual'")
    body = client.get("/api/control").json()
    fan = next(a for a in body["actuators"] if a["location"] == "pokoj" and a["actuator"] == "wentylator")
    assert fan["on"] is True and fan["last_command"]["source"] == "manual" and fan["manual_hold_until"]
    assert next(r for r in body["rules"] if r["rule"] == "co2_ventilation")["mode"] == "predictive"
    assert len(client.get("/api/commands").json()) == 2
    assert len(client.get("/api/commands", params={"shadow": False}).json()) == 1

    assert client.put("/api/control/rules/co2_ventilation", json={"enabled": False, "mode": "reactive"}).json() == \
        {"rule": "co2_ventilation", "enabled": False, "mode": "reactive"}
    rule = next(r for r in client.get("/api/control").json()["rules"] if r["rule"] == "co2_ventilation")
    assert rule["enabled"] is False and rule["mode"] == "reactive"
    assert client.put("/api/control/rules/rain_window", json={"mode": "reactive"}).status_code == 422
    assert client.put("/api/control/rules/nie_ma", json={}).status_code == 404


@db
def test_control_advice_only_current_and_enabled(client):
    import psycopg
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE control_rules")
        conn.execute("DELETE FROM measurements WHERE device_id = 'sterowanie-pokoj'")
        conn.execute("INSERT INTO commands (location, actuator, action, source) VALUES ('pokoj', 'wentylator', 'off', 'auto')")
        for q, age in (("advice_lights", "2 hours"), ("advice_cold_window", "50 minutes")):
            conn.execute("INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind, "
                         "value_bool, seq, quality_status, adapter, protocol, raw) VALUES (now() - %s::interval, now(), "
                         "'pokoj', 'sterowanie-pokoj', 'control', %s, 'state', true, 1, 'good', 'analytics', 'internal', "
                         "'{\"reason\": \"x\"}')", (age, q))
    # „wyłącz światło” zostaje, zwykłe sprzed 50 min nie
    assert [a["rule"] for a in client.get("/api/control").json()["advice"]] == ["advice_lights"]
    client.put("/api/control/rules/advice_lights", json={"enabled": False})
    assert client.get("/api/control").json()["advice"] == []
