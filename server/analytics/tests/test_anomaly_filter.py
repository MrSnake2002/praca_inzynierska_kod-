from datetime import datetime, timedelta, timezone

from analytics.anomaly_filter import Flagged, flags

T0 = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)


def row(device, minutes, quantity="temperature"):
    return {"device_id": device, "quantity": quantity, "ts": T0 + timedelta(minutes=minutes)}


def test_reading_inside_episode_is_dropped():
    f = Flagged()
    f.add("dht22-gpio17", "temperature", T0 + timedelta(minutes=2), T0 + timedelta(minutes=4))
    kept, dropped = f.split([row("dht22-gpio17", m) for m in range(6)] + [row("am2302-gpio5", 3)])
    assert [r["ts"].minute for r in dropped] == [2, 3, 4]          # granice epizodu też odrzucone
    assert {r["device_id"] for r in kept} == {"dht22-gpio17", "am2302-gpio5"}
    assert flags(dropped) == ["anomaly:dht22-gpio17"]


def test_episode_of_other_quantity_does_not_filter():
    f = Flagged()
    f.add("powietrze_aqara", "humidity", T0, T0 + timedelta(minutes=10))
    kept, dropped = f.split([row("powietrze_aqara", 5, "temperature")])
    assert dropped == [] and len(kept) == 1


def test_quantity_argument_for_rows_without_quantity():
    f = Flagged()
    f.add("sen0159-a1", "co2", T0, T0)            # epizod jednego odczytu (np. skok)
    rows = [{"device_id": "sen0159-a1", "ts": T0}, {"device_id": "sen0159-a1", "ts": T0 + timedelta(minutes=1)}]
    kept, dropped = f.split(rows, "co2")
    assert len(kept) == 1 and len(dropped) == 1


def test_empty_filter_keeps_everything():
    rows = [row("dht22-gpio17", 0)]
    assert Flagged().split(rows) == (rows, [])
    assert flags([]) == []
