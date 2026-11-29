from datetime import datetime, timedelta, timezone

from analytics import eval_anomaly, eval_fusion, eval_presence

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def test_t7_rejecting_methods_are_robust_to_step():
    readings = eval_fusion.synthetic(T0, hours=24)
    _, summary = eval_fusion.evaluate(readings, "temperature", T0, T0 + timedelta(hours=24), timedelta(hours=6))
    rmse = {(r[1], r[2]): r[4] for r in summary}
    # skok +4 °C jednego z czterech: średnia +1 °C
    assert abs(rmse[("skok", "srednia")] - 1.0) < 0.05
    assert rmse[("skok", "odrzucanie")] < 0.3 and rmse[("skok", "kalman")] < 0.3


def test_t7_inject_only_touches_window_of_one_device():
    r = [(T0 + timedelta(minutes=i), d, 20.0, 0.5) for i in range(120) for d in ("a", "b")]
    out = eval_fusion.inject(r, "a", "skok", [T0 + timedelta(minutes=30)], "temperature")
    changed = [(x[0], x[1]) for x, y in zip(r, out) if x != y]
    assert {d for _, d in changed} == {"a"} and len(changed) == 60


def test_t9_gap_is_detected_as_missing():
    points = [(T0 + timedelta(seconds=10 * i), 20.0 + 0.01 * (i % 7)) for i in range(2000)]
    w = T0 + timedelta(hours=2)
    faulty = eval_anomaly.inject(points, "przerwa", [w], "temperature")
    alarms = eval_anomaly.missing_alarms(faulty)
    assert alarms and alarms[0][1] == "missing" and w <= alarms[0][0] <= w + timedelta(minutes=16)


def test_t9_score_counts_only_episodes_starting_in_fault():
    w = T0 + timedelta(hours=5)
    result = {"windows": [w], "episodes": {
        "zscore": [(w + timedelta(minutes=3), w + timedelta(minutes=20))],
        "spike": [(T0, w + timedelta(minutes=5))],       # trwał już przed usterką: nie jest wykryciem
    }}
    s = eval_anomaly.score(result, timedelta(minutes=60))
    assert s["zscore"]["detected"] == 1 and s["zscore"]["delays"] == [3.0]
    assert s["spike"]["detected"] == 0
    assert s["dowolna"]["detected"] == 1


def test_t8_confusion_and_likelihood_ratios():
    minutes = [T0 + timedelta(minutes=i) for i in range(10)]
    real = eval_presence.truth([(T0, T0 + timedelta(minutes=5))], minutes)
    assert real == [True] * 5 + [False] * 5
    radar = eval_presence.sensor_minutes([(T0, True), (T0 + timedelta(minutes=4), False)], minutes)
    c = eval_presence.confusion(radar, real)
    assert (c["tp"], c["fn"], c["tn"], c["fp"]) == (4, 1, 5, 0)
    lr_pos, lr_neg = eval_presence.likelihood_ratios(c)
    assert lr_pos > 100 and abs(lr_neg - 0.2) < 1e-9
