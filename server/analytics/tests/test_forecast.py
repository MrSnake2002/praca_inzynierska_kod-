import random
from datetime import datetime, timedelta, timezone
from math import sin

from analytics.forecast import forecast_all, holt, linear, naive
from analytics.forecast_job import fill_gaps

T0 = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)


def by(forecasts, method, h):
    return next(f for f in forecasts if f.method == method and f.horizon == h)


def test_too_short_history():
    assert forecast_all([20.0] * 10, [15]) == []


def test_constant_series_all_methods_exact():
    fs = forecast_all([21.0] * 120, [15, 60])
    assert all(abs(f.value - 21.0) < 1e-9 for f in fs)


def test_trend_is_followed_by_linear_and_holt_not_naive():
    y = [20.0 + 0.02 * i for i in range(120)]  # +1,2 °C/h, np. grzejnik
    truth = 20.0 + 0.02 * (119 + 30)
    fs = forecast_all(y, [30])
    assert abs(by(fs, "linear", 30).value - truth) < 0.01
    assert abs(by(fs, "holt", 30).value - truth) < 0.05
    assert abs(by(fs, "naive", 30).value - truth) > 0.5


def test_intervals_widen_with_horizon_and_cover_value():
    random.seed(1)
    y = [20.0 + 0.5 * sin(i / 40) + random.gauss(0, 0.05) for i in range(180)]
    for method in (naive, linear, holt):
        f15, f60 = method(y, [15, 60])
        assert f15.lower <= f15.value <= f15.upper
        assert (f60.upper - f60.lower) > (f15.upper - f15.lower)


def test_fill_gaps():
    rows = [{"t": T0 + timedelta(minutes=m), "v": float(m)} for m in (0, 1, 3, 4)]
    assert fill_gaps(rows, T0 + timedelta(minutes=4)) == [0.0, 1.0, 1.0, 3.0, 4.0]
    # długa luka: zostaje tylko część po niej
    rows = [{"t": T0, "v": 1.0}, {"t": T0 + timedelta(minutes=20), "v": 2.0}]
    assert fill_gaps(rows, T0 + timedelta(minutes=20)) == [2.0]
    # brak świeżych danych
    assert fill_gaps(rows, T0 + timedelta(minutes=40)) is None
