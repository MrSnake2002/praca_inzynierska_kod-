import json
import os
from datetime import datetime, timezone

import pytest

from ingest.main import handle
from ingest.validate import Rejected, Validator, to_row

TOPIC = "iot/v1/pokoj/dht22-gpio17/temperature"


def record(**changes):
    rec = {
        "schema": "iot.measurement/v1", "kind": "measurement", "device_id": "dht22-gpio17",
        "sensor_type": "DHT22", "location": "pokoj", "quantity": "temperature", "value": 22.7,
        "unit": "Cel", "ts_event": "2026-11-02T00:56:50.478Z", "ts_ingest": "2026-11-02T00:56:50.501Z",
        "seq": 33, "quality": {"status": "good", "flags": [], "uncertainty": 0.5},
        "source": {"adapter": "dht-adapter", "protocol": "gpio-dht", "raw": "22700"},
    }
    rec.update(changes)
    return rec


@pytest.fixture(scope="module")
def validator():
    return Validator()


class FakeStore:
    def __init__(self):
        self.rows, self.rejected, self.status = [], [], []

    def insert_measurement(self, row):
        key = (row["device_id"], row["quantity"], row["seq"], row["ts"])
        if any((r["device_id"], r["quantity"], r["seq"], r["ts"]) == key for r in self.rows):
            return False
        self.rows.append(row)
        return True

    def insert_rejected(self, topic, payload, error):
        self.rejected.append((topic, error))

    def insert_status(self, location, adapter, state):
        self.status.append((location, adapter, state))


def test_valid_record(validator):
    rec = validator.parse(TOPIC, json.dumps(record()).encode())
    assert rec["value"] == 22.7


@pytest.mark.parametrize("payload, message", [
    (b"nie json", "to nie jest JSON"),
    (json.dumps(record(value=[1, 2])).encode(), "value"),
    (json.dumps(record(unit=5)).encode(), "unit"),
    (json.dumps(record(ts_event="wczoraj")).encode(), "ts_event"),
    (json.dumps({k: v for k, v in record().items() if k != "seq"}).encode(), "seq"),
])
def test_invalid_records(validator, payload, message):
    with pytest.raises(Rejected, match=message):
        validator.parse(TOPIC, payload)


def test_topic_must_match_record(validator):
    with pytest.raises(Rejected, match="nie pasuje"):
        validator.parse("iot/v1/pokoj/dht22-gpio17/humidity", json.dumps(record()).encode())


def test_to_row_types():
    row = to_row(record())
    assert row["ts"] == datetime(2026, 11, 2, 0, 56, 50, 478000, tzinfo=timezone.utc)
    assert (row["value_num"], row["value_bool"], row["value_text"]) == (22.7, None, None)
    row = to_row(record(kind="state", quantity="door_closed", value=True, unit=None))
    assert (row["value_num"], row["value_bool"], row["value_text"]) == (None, True, None)
    row = to_row(record(kind="state", quantity="air_quality", value="good", unit=None))
    assert (row["value_num"], row["value_bool"], row["value_text"]) == (None, None, "good")
    assert to_row(record(value=120))["value_num"] == 120.0


def test_handle(validator):
    store = FakeStore()
    payload = json.dumps(record()).encode()
    assert handle(TOPIC, payload, validator, store) == "stored"
    assert handle(TOPIC, payload, validator, store) == "duplicate"
    assert handle(TOPIC, b"{}", validator, store) == "rejected"
    assert handle("iot/v1/pokoj/dht-adapter/status", b"online", validator, store) == "status"
    assert store.status == [("pokoj", "dht-adapter", "online")]
    assert len(store.rows) == 1 and len(store.rejected) == 1


@pytest.mark.skipif("TEST_DATABASE_URL" not in os.environ, reason="brak TEST_DATABASE_URL (baza testowa)")
def test_store_against_database(validator):
    import psycopg

    from ingest.store import Store

    store = Store(os.environ["TEST_DATABASE_URL"])
    row = to_row(record(seq=int(datetime.now().timestamp())))
    assert store.insert_measurement(row) is True
    assert store.insert_measurement(row) is False  # duplikat QoS 1
    store.insert_rejected(TOPIC, b"{}", "test")
    store.insert_status("pokoj", "dht-adapter", "online")
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as conn:
        value = conn.execute("SELECT value_num FROM measurements WHERE seq = %s", (row["seq"],)).fetchone()
    assert value == (22.7,)


# sterowanie
from ingest import actuator_sim, control  # noqa: E402


def test_simulator_acknowledges_command():
    topic, ack = actuator_sim.respond("iot/cmd/v1/pokoj/wentylator", b'{"id": 5, "action": "on"}')
    assert topic == "iot/ack/v1/pokoj/wentylator"
    assert (ack["id"], ack["state"], ack["ok"]) == (5, "on", True)
    assert actuator_sim.respond("iot/cmd/v1/pokoj/wentylator", b"zle") is None
    _, bad = actuator_sim.respond("iot/cmd/v1/pokoj/wentylator", b'{"id": 6, "action": "blink"}')
    assert bad["ok"] is False
    parsed = control.parse_ack(topic, json.dumps(ack).encode())
    assert (parsed["id"], parsed["ok"], parsed["state"]) == (5, True, "on")
    assert control.parse_ack("iot/ack/v1/x", b"{}") is None


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="brak TEST_DATABASE_URL")
def test_dispatch_and_ack_in_db():
    import psycopg
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as conn:
        conn.execute(control.SCHEMA)
        conn.execute("TRUNCATE commands")
        conn.execute("INSERT INTO commands (location, actuator, action, source) VALUES ('pokoj', 'wentylator', 'on', 'manual')")
        sent = []
        assert control.dispatch(conn, lambda t, p: sent.append((t, p)) or True) == 1
        assert sent[0][0] == "iot/cmd/v1/pokoj/wentylator"
        assert control.dispatch(conn, lambda t, p: True) == 0          # już wysłane
        cmd_id = json.loads(sent[0][1])["id"]
        topic, ack = actuator_sim.respond(sent[0][0], sent[0][1].encode())
        assert control.store_ack(conn, control.parse_ack(topic, json.dumps(ack).encode()))
        status, state = conn.execute("SELECT status, ack_state FROM commands WHERE id = %s", (cmd_id,)).fetchone()
        assert (status, state) == ("acked", "on")
        on = conn.execute("SELECT value_bool FROM measurements WHERE device_id = 'wentylator' "
                          "AND quantity = 'actuator_on'").fetchone()[0]
        assert on is True


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="brak TEST_DATABASE_URL")
def test_old_pending_command_expires_instead_of_being_sent():
    import psycopg
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as conn:
        conn.execute(control.SCHEMA)
        conn.execute("TRUNCATE commands")
        conn.execute("INSERT INTO commands (ts, location, actuator, action, source) VALUES "
                     "(now() - interval '11 minutes', 'pokoj', 'wentylator', 'on', 'auto'), "
                     "(now() - interval '1 minute', 'pokoj', 'alarm_okna', 'on', 'auto')")
        sent = []
        assert control.dispatch(conn, lambda t, p: sent.append(t) or True) == 1
        assert sent == ["iot/cmd/v1/pokoj/alarm_okna"]
        assert conn.execute("SELECT status FROM commands WHERE actuator = 'wentylator'").fetchone()[0] == "expired"
