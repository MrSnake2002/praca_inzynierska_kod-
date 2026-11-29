import random
from datetime import datetime, timedelta, timezone
from math import sqrt
from statistics import pstdev

from analytics.kalman import RESET_AFTER, State, predict, run, update

T0 = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)


def at(s):
    return T0 + timedelta(seconds=s)


def test_update_moves_toward_measurement_and_shrinks_variance():
    s, ok, _ = update(State(20.0, 0.25, T0), 21.0, 0.25)
    assert ok and abs(s.x - 20.5) < 1e-9 and abs(s.p - 0.125) < 1e-9


def test_predict_grows_variance_with_time():
    s = predict(State(20.0, 0.1, T0), at(600), q=0.01)
    assert abs(s.p - 0.2) < 1e-9 and s.t == at(600)


def test_gate_rejects_inconsistent_reading_even_with_two_sensors():
    readings = [(at(10 * i), "dht", 20.0, 0.5) for i in range(30)] + [(at(305), "zepsuty", 35.0, 0.5)]
    res = run(None, readings, "temperature")
    assert [st.device_id for st in res.steps if not st.accepted] == ["zepsuty"]
    assert abs(res.state.x - 20.0) < 0.1


def test_filter_smooths_noise():
    random.seed(1)
    readings = [(at(10 * i), "dht", 20.0 + random.gauss(0, 0.5), 0.5) for i in range(360)]
    res = run(None, readings, "temperature")
    xs, s = [], None
    for r in readings:   # przebieg krok po kroku, żeby zebrać kolejne oszacowania
        s = run(s, [r], "temperature").state
        xs.append(s.x)
    assert pstdev(xs[60:]) < 0.5 / 3          # wynik dużo spokojniejszy niż surowy szum
    assert sqrt(res.state.p) < 0.5


def test_real_step_change_resets_filter():
    readings = [(at(10 * i), "a", 20.0, 0.3) for i in range(60)]
    readings += [(at(600 + 10 * i), "a", 26.0, 0.3) for i in range(RESET_AFTER + 2)]
    res = run(None, readings, "temperature")
    assert res.resets == 1 and abs(res.state.x - 26.0) < 0.3


def test_old_readings_are_skipped_and_state_continues():
    s = State(20.0, 0.1, at(100))
    res = run(s, [(at(50), "a", 30.0, 0.5), (at(110), "a", 20.2, 0.5)], "temperature")
    assert len(res.steps) == 1 and res.state.t == at(110)
