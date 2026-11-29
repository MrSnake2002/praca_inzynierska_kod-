from datetime import datetime, timedelta, timezone

import pytest

from analytics import ventilation as v
from analytics.main import fuse_ventilation, previous_level, ventilation_inputs

NOW = datetime(2026, 11, 7, 20, 0, tzinfo=timezone.utc)


def co2_trend(start, per_min, minutes=15):
    return [(NOW - timedelta(minutes=minutes - i), start + per_min * i) for i in range(minutes + 1)]


def test_indicator_is_linear_between_thresholds():
    assert v.indicator("co2", 600) == 0
    assert v.indicator("co2", 1000) == pytest.approx(1 / 3)
    assert v.indicator("co2", 2000) == 1
    assert v.indicator("humidity", 67.5) == pytest.approx(0.5)


def test_worst_parameter_decides():
    r = v.evaluate(v.Inputs({"co2": 900, "humidity": 72, "tvoc": 200}), NOW)
    assert r.raw["decisive"] == "humidity"
    assert r.need == pytest.approx(0.8)
    assert r.state == v.AIR


def test_states_from_co2():
    assert v.evaluate(v.Inputs({"co2": 700}), NOW).state == v.OK
    assert v.evaluate(v.Inputs({"co2": 1100}), NOW).state == v.AIR
    assert v.evaluate(v.Inputs({"co2": 1500}), NOW).state == v.URGENT
    assert v.evaluate(v.Inputs({}), NOW) is None


def test_hysteresis_holds_level_near_threshold():
    # 980 ppm: tuż pod progiem, zostaje „wietrz”
    assert v.level(v.indicator("co2", 980), v.AIR) == v.AIR
    assert v.level(v.indicator("co2", 900), v.AIR) == v.OK
    assert v.level(v.indicator("co2", 1380), v.URGENT) == v.URGENT
    assert v.level(v.indicator("co2", 1200), v.URGENT) == v.AIR


def test_empty_room_lowers_state():
    r = v.evaluate(v.Inputs({"co2": 1500}, presence=0.1), NOW)
    assert (r.level, r.state) == (v.URGENT, v.AIR)
    assert "empty_room" in r.flags


def test_open_window_means_airing():
    hist = co2_trend(1200, 5)   # okno otwarte 20 min, a CO2 rośnie
    r = v.evaluate(v.Inputs({"co2": 1275}, window_open=True, open_since=NOW - timedelta(minutes=20),
                            co2_history=hist), NOW)
    assert r.state == v.AIRING
    assert "ventilation_ineffective" in r.flags
    assert r.minutes is None
    r = v.evaluate(v.Inputs({"co2": 650, "humidity": 50}, window_open=True, open_since=NOW), NOW)
    assert "can_close" in r.flags and "ventilation_ineffective" not in r.flags


def test_forecast_minutes_to_limit():
    r = v.evaluate(v.Inputs({"co2": 850}, co2_history=co2_trend(775, 5)), NOW)
    assert r.minutes == pytest.approx(30)
    assert v.evaluate(v.Inputs({"co2": 850}, co2_history=co2_trend(850, 0.5)), NOW).minutes is None  # szum
    assert v.evaluate(v.Inputs({"co2": 850}, co2_history=co2_trend(850, 5)[:3]), NOW).minutes is None
    assert v.evaluate(v.Inputs({"co2": 1100}, co2_history=co2_trend(1025, 5)), NOW).minutes is None


def test_inputs_prefer_fusion_and_read_window():
    rows = [
        {"device_id": "sen", "quantity": "co2", "kind": "measurement", "value_num": 1100.0, "uncertainty": 50.0,
         "quality_status": "good", "ts": NOW - timedelta(minutes=1)},
        {"device_id": "dht", "quantity": "humidity", "kind": "measurement", "value_num": 80.0, "uncertainty": 2.0,
         "quality_status": "good", "ts": NOW - timedelta(minutes=1)},
    ]
    fused = [{"quantity": "humidity", "value_num": 55.0, "uncertainty": 1.0}]
    presence = [{"quantity": "presence_probability", "value_num": 90.0}]
    windows = [{"device_id": "okno", "ts": NOW - timedelta(minutes=30), "value_bool": False},
               {"device_id": "okno", "ts": NOW - timedelta(minutes=2), "value_bool": True}]
    inp = ventilation_inputs(rows, fused, presence, windows, [], NOW)
    assert inp.values == {"co2": 1100.0, "humidity": 55.0}
    assert inp.sigmas["co2"] == 50.0
    assert inp.window_open is False and inp.presence == 0.9
    out = fuse_ventilation(inp, NOW, None)
    assert [r["quantity"] for r in out] == ["ventilation_need", "ventilation_state"]
    assert out[0]["value_num"] == pytest.approx(50.0)
    assert out[0]["uncertainty"] == pytest.approx(8.3)
    assert out[1]["value_num"] == v.AIR
    assert previous_level(out[1]["raw"]) == v.AIR
    assert previous_level(None) is None and previous_level("zepsute") is None
    windows.append({"device_id": "okno", "ts": NOW - timedelta(minutes=1), "value_bool": False})
    inp = ventilation_inputs(rows, fused, presence, windows, [], NOW)
    assert inp.window_open is True and inp.open_since == NOW - timedelta(minutes=1)
