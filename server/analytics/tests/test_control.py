from datetime import datetime, timedelta, timezone

from analytics import control as c

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
HERE = dict(presence=0.9, window_open=False)


def test_reactive_waits_for_threshold_predictive_acts_on_forecast():
    inp = c.Inputs(co2=900, minutes_to_limit=10, **HERE)
    assert c.co2_decision(inp, c.REACTIVE, False).on is False
    d = c.co2_decision(inp, c.PREDICTIVE, False)
    assert d.on is True and "prognoza" in d.reason
    assert c.co2_decision(c.Inputs(co2=1050, **HERE), c.REACTIVE, False).on is True


def test_hysteresis_keeps_fan_on_until_900():
    assert c.co2_decision(c.Inputs(co2=950, **HERE), c.REACTIVE, True).on is True
    assert c.co2_decision(c.Inputs(co2=950, **HERE), c.REACTIVE, False).on is False
    assert c.co2_decision(c.Inputs(co2=880, **HERE), c.REACTIVE, True).on is False


def test_no_ventilation_when_empty_or_window_open():
    assert c.co2_decision(c.Inputs(co2=1500, presence=0.1, window_open=False), c.REACTIVE, True).on is False
    assert c.co2_decision(c.Inputs(co2=1500, presence=0.9, window_open=True), c.REACTIVE, True).on is False

def test_safe_off_without_data_or_with_anomaly():
    d = c.co2_decision(c.Inputs(co2=None, **HERE), c.REACTIVE, True)
    assert d.on is False and "brak danych" in d.reason
    d = c.co2_decision(c.Inputs(co2=1500, anomalies=frozenset({"co2"}), **HERE), c.REACTIVE, True)
    assert d.on is False and "anomalia" in d.reason
    assert c.rain_decision(c.Inputs(rain=None, window_open=True)).on is False
    assert c.rain_decision(c.Inputs(rain=True, window_open=None)).on is False
    assert c.rain_decision(c.Inputs(rain=True, window_open=True, anomalies=frozenset({"rain_level"}))).on is False
    assert c.rain_decision(c.Inputs(rain=True, window_open=True)).on is True


def test_min_switch_interval():
    on = c.Decision(True, "x")
    assert c.switch(c.State(False, NOW - timedelta(minutes=2)), on, NOW, timedelta(minutes=5)) is None
    assert c.switch(c.State(False, NOW - timedelta(minutes=6)), on, NOW, timedelta(minutes=5)) is on
    assert c.switch(c.State(True, None), on, NOW, timedelta(minutes=5)) is None   # bez zmiany


def test_rain_and_advices():
    assert c.rain_decision(c.Inputs(rain=True, window_open=True)).on is True
    assert c.rain_decision(c.Inputs(rain=True, window_open=False)).on is False
    assert c.rain_decision(c.Inputs(rain=None, window_open=True)).on is False   # brak danych: stan bezpieczny
    assert c.advice_lights(c.Inputs(presence=0.1, last_presence=NOW - timedelta(minutes=20)), NOW).on is True
    assert c.advice_lights(c.Inputs(presence=0.1, last_presence=NOW - timedelta(minutes=5)), NOW).on is False
    assert c.advice_cold_window(c.Inputs(window_open=True, temperature=19.0, temperature_at_open=21.5)).on is True
    assert c.advice_cold_window(c.Inputs(window_open=True, temperature=21.0, temperature_at_open=21.5)).on is False


def test_run_writes_commands_shadow_and_respects_manual_hold():
    import os

    import psycopg
    import pytest
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("brak TEST_DATABASE_URL")
    with psycopg.connect(dsn, autocommit=True) as conn:
        c.ensure_schema(conn)
        conn.execute("TRUNCATE commands, control_rules")
        inp = c.Inputs(co2=950, minutes_to_limit=8, rain=True, **HERE)
        out = c.run(conn, "pokoj", inp, NOW)
        rows = conn.execute("SELECT actuator, action, mode, status FROM commands ORDER BY id").fetchall()
        # predykcyjny włącza, reaktywny (cień) jeszcze nie
        assert rows == [("wentylator", "on", "predictive", "pending")]
        assert {a["advice"] for a in out if "advice" in a} == {"advice_lights", "advice_cold_window"}
        # minutę później reaktywny też
        c.run(conn, "pokoj", c.Inputs(co2=1010, **HERE), NOW + timedelta(minutes=1))
        assert conn.execute("SELECT count(*) FROM commands WHERE status = 'shadow' AND action = 'on'").fetchone()[0] == 1
        # ręczne wyłączenie blokuje regułę na 30 min
        conn.execute("INSERT INTO commands (ts, location, actuator, action, source) "
                     "VALUES (%s, 'pokoj', 'wentylator', 'off', 'manual')", (NOW + timedelta(minutes=2),))
        c.run(conn, "pokoj", c.Inputs(co2=1300, **HERE), NOW + timedelta(minutes=10))
        last = conn.execute("SELECT action, source FROM commands WHERE status <> 'shadow' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        assert last == ("off", "manual")
        # reaktywny z ustawień, predykcyjny w cieniu
        conn.execute("INSERT INTO control_rules VALUES ('co2_ventilation', true, 'reactive')")
        assert c.rule_settings(conn)["co2_ventilation"] == (True, "reactive")


def test_disabled_rule_turns_off_what_it_turned_on():
    import os

    import psycopg
    import pytest
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("brak TEST_DATABASE_URL")
    with psycopg.connect(dsn, autocommit=True) as conn:
        c.ensure_schema(conn)
        conn.execute("TRUNCATE commands, control_rules")
        # wentylator i alarm włączone przez reguły
        c.run(conn, "pokoj", c.Inputs(co2=1200, presence=0.9, window_open=False), NOW)
        c.run(conn, "pokoj", c.Inputs(rain=True, presence=0.9, window_open=True), NOW + timedelta(minutes=1))
        conn.execute("INSERT INTO control_rules VALUES ('co2_ventilation', false, NULL), ('rain_window', false, NULL)")
        # odznaczenie: wyłączone od razu
        out = c.run(conn, "pokoj", c.Inputs(co2=1200, rain=True, presence=0.9, window_open=True),
                    NOW + timedelta(minutes=2))
        offs = {(r["actuator"], r["action"], r["reason"]) for r in out if r.get("status") == "pending"}
        assert offs == {("wentylator", "off", "reguła wyłączona"), ("alarm_okna", "off", "reguła wyłączona")}
        assert not [r for r in c.run(conn, "pokoj", c.Inputs(), NOW + timedelta(minutes=3)) if r.get("status") == "pending"]
        # element włączony ręcznie zostaje włączony
        conn.execute("INSERT INTO commands (ts, location, actuator, action, source) "
                     "VALUES (%s, 'pokoj', 'wentylator', 'on', 'manual')", (NOW + timedelta(minutes=4),))
        assert not [r for r in c.run(conn, "pokoj", c.Inputs(), NOW + timedelta(minutes=5)) if r.get("status") == "pending"]


def test_simulation_predictive_reduces_time_above_limit():
    from analytics import control_sim
    room = control_sim.Room()
    c = 800.0
    for _ in range(1200):                             # stała czasowa 2 h przy 0,5 wymiany/h
        c = room.step(c, 0, False)
    assert abs(c - room.outdoor) < 1                    # pusty pokój wraca do tła
    results = control_sim.compare(runs=3)
    above = {mode: sum(r.above_min for r in rs) for mode, rs in results.items()}
    assert above["predictive"] < above["reactive"]
    assert all(r.fan_min > 0 and r.switches > 0 for rs in results.values() for r in rs)
    assert "predictive" in control_sim.summary(results)


def test_advice_written_on_change_and_every_30_min():
    import os

    import psycopg
    import pytest
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("brak TEST_DATABASE_URL")
    from analytics.main import advice_changed
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM measurements WHERE device_id = 'sterowanie-pokoj'")
        conn.execute("INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind, "
                     "value_bool, seq, quality_status, adapter, protocol) VALUES "
                     "(%s, %s, 'pokoj', 'sterowanie-pokoj', 'control', 'advice_lights', 'state', true, 1, 'good', "
                     "'analytics', 'internal')", (NOW - timedelta(minutes=10),) * 2)
        advices = [{"advice": "advice_lights", "on": True, "reason": "x"},
                   {"advice": "advice_cold_window", "on": False, "reason": "y"}]
        # 10 min bez zmiany: pomijane, pierwszy zapis: zapisywany
        assert [a["advice"] for a in advice_changed(conn, "pokoj", advices, NOW)] == ["advice_cold_window"]
        # zmiana stanu: zapisywane od razu
        assert len(advice_changed(conn, "pokoj", [{"advice": "advice_lights", "on": False, "reason": "z"}], NOW)) == 1
        # zalecenie zwykłe: odświeżenie po 30 min bez zapisu
        cold = [{"advice": "advice_cold_window", "on": True, "reason": "y"}]
        conn.execute("INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind, "
                     "value_bool, seq, quality_status, adapter, protocol) VALUES "
                     "(%s, %s, 'pokoj', 'sterowanie-pokoj', 'control', 'advice_cold_window', 'state', true, 1, "
                     "'good', 'analytics', 'internal')", (NOW - timedelta(minutes=10),) * 2)
        assert advice_changed(conn, "pokoj", cold, NOW) == []
        assert len(advice_changed(conn, "pokoj", cold, NOW + timedelta(minutes=25))) == 1
        # „wyłącz światło” raz, dopóki nikt nie wróci
        assert advice_changed(conn, "pokoj", advices[:1], NOW + timedelta(hours=3)) == []
