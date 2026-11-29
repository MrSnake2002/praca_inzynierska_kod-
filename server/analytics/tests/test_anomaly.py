from datetime import datetime, timedelta, timezone

from analytics.anomaly import Point, check_missing, detect
from analytics.anomaly_job import scan_series

T0 = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)


def series(values, step_s=10):
    return [Point(T0 + timedelta(seconds=i * step_s), v) for i, v in enumerate(values)]


def methods(found):
    return sorted(a.method for a in found)


def test_normal_noise_is_not_anomalous():
    hist = series([20.0 + 0.1 * (i % 3) for i in range(60)])
    p = Point(hist[-1].ts + timedelta(seconds=10), 20.2)
    assert detect("temperature", p, hist, sigma_floor=0.5) == []


def test_out_of_range_humidity():
    assert methods(detect("humidity", Point(T0, 120.0), [])) == ["range"]


def test_spike_and_zscore_for_sudden_jump():
    hist = series([20.0 + 0.1 * (i % 3) for i in range(60)])
    p = Point(hist[-1].ts + timedelta(seconds=10), 27.0)
    assert methods(detect("temperature", p, hist, sigma_floor=0.5)) == ["spike", "zscore"]


def test_slow_drift_is_not_a_spike():
    # +3 °C/h (grzanie): ani spike, ani zscore
    hist = series([20.0 + 0.05 * i for i in range(60)], step_s=60)
    p = Point(hist[-1].ts + timedelta(minutes=1), 20.0 + 0.05 * 60)
    assert "spike" not in methods(detect("temperature", p, hist, sigma_floor=0.5))


def test_sigma_floor_prevents_alarm_on_flat_series():
    hist = series([20.0] * 60)
    p = Point(hist[-1].ts + timedelta(seconds=10), 20.3)  # MAD = 0, ale zmiana w granicy niepewności
    assert "zscore" not in methods(detect("temperature", p, hist, sigma_floor=0.5))


def test_stuck_sensor():
    hist = series([45.0] * 80, step_s=100)  # > 2 h tej samej wartości
    p = Point(hist[-1].ts + timedelta(seconds=100), 45.0)
    assert methods(detect("humidity", p, hist)) == ["stuck"]


def test_missing_data():
    assert check_missing(T0, T0 + timedelta(minutes=10)) is None
    assert check_missing(T0, T0 + timedelta(minutes=20)).method == "missing"
    assert check_missing(T0, T0 + timedelta(minutes=20), min_gap=timedelta(minutes=30)) is None


def rows_of(values, new_from):
    return [{"ts": p.ts, "value_num": p.value, "uncertainty": 0.5, "is_new": i >= new_from}
            for i, p in enumerate(series(values))]


def test_single_bad_reading_does_not_cause_followup_alarms():
    values = [20.0 + 0.1 * (i % 3) for i in range(60)] + [35.0, 20.1, 20.0]
    actions = scan_series(rows_of(values, 60), [], "temperature")
    assert {(a.row["value_num"], a.anomaly.method) for a in actions} == {(35.0, "spike"), (35.0, "zscore")}
    assert all(a.is_new for a in actions)  # powrót do 20.1 nie jest nowym "skokiem"


def test_heated_sensor_gives_one_episode_per_method():
    # czujnik ogrzany dłonią: szybki wzrost, kilka minut wysoko, powolny powrót
    warm = [20.0 + 0.1 * (i % 3) for i in range(60)]
    heated = [24.0, 27.0, 29.0] + [30.0 + 0.1 * (i % 2) for i in range(30)] + [29.0 - 0.5 * i for i in range(18)]
    actions = scan_series(rows_of(warm + heated, 60), [], "temperature")
    starts = {(a.anomaly.method, a.start) for a in actions}
    methods_started = sorted(m for m, _ in starts)
    assert methods_started == ["spike", "zscore"]  # jeden epizod skoku i jeden odchylenia, nie dziesiątki
    spike = [a for a in actions if a.anomaly.method == "spike"]
    assert len(spike) == 4 and spike[0].is_new and not spike[-1].is_new  # wzrost 24 -> 27 -> 29 -> 30


def test_episode_continues_across_cycles():
    values = [20.0 + 0.1 * (i % 3) for i in range(60)] + [30.0, 30.1, 30.0, 30.1]
    first = scan_series(rows_of(values[:62], 60), [], "temperature")
    z = next(a for a in first if a.anomaly.method == "zscore")
    episodes = [{"ts": z.start, "ts_end": values and series(values)[61].ts, "method": "zscore"}]
    second = scan_series(rows_of(values, 62), episodes, "temperature")
    zs = [a for a in second if a.anomaly.method == "zscore"]
    assert zs and all(a.start == z.start and not a.is_new for a in zs)


def test_arduino_analog_noise_is_not_zscore_anomaly():
    # Arduino: bez z-score
    for quantity, flat, jump in (("rain_level", 0.0, 15.0), ("co2_voltage", 2.3, 2.6)):
        hist = series([flat] * 30)
        p = Point(hist[-1].ts + timedelta(seconds=10), jump)
        assert "zscore" not in methods(detect(quantity, p, hist))


def test_co2_ppm_needs_large_deviation():
    hist = series([450.0] * 30)
    assert "zscore" not in methods(detect("co2", Point(hist[-1].ts + timedelta(seconds=10), 600.0), hist))
    assert "zscore" in methods(detect("co2", Point(hist[-1].ts + timedelta(seconds=10), 2000.0), hist))
