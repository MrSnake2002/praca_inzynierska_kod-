from datetime import datetime, timedelta, timezone

from analytics import consistency as c

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
STEP = timedelta(minutes=10)


def buckets(hours: float, fn):
    # fn(i, t) dla przedziałów 10 min
    n = int(hours * 6)
    start = NOW - timedelta(hours=hours)
    return {start + i * STEP: fn(i, start + i * STEP) for i in range(n)}


def test_cusum_detects_slow_drift_and_its_start():
    fusion = buckets(48, lambda i, t: 21.0 + 0.5 * ((i % 6) - 3) / 3)        # pokój: wahania
    drift_from = NOW - timedelta(hours=12)

    def sensor(i, t):
        offset = 0.4 + (0.02 * (t - drift_from) / STEP if t >= drift_from else 0.0)   # +0,12 °C/h
        return fusion[t] + offset + (0.03 if i % 2 else -0.03)

    found = c.check_drift("temperature", buckets(48, sensor), fusion, NOW)
    assert found is not None and found.anomaly.method == "drift"
    assert drift_from - timedelta(hours=1) <= found.start <= drift_from + timedelta(hours=3)
    assert "w górę" in found.anomaly.detail


def test_constant_offset_is_not_drift():
    fusion = buckets(48, lambda i, t: 21.0)
    sensor = buckets(48, lambda i, t: 21.8 + (0.05 if i % 2 else -0.05))   # SAMJIN zawyża o 0,8 °C, stale
    assert c.check_drift("temperature", sensor, fusion, NOW) is None


def test_drift_needs_reference_period():
    fusion = buckets(20, lambda i, t: 21.0)
    sensor = buckets(20, lambda i, t: 21.0 + 0.1 * i)
    assert c.check_drift("temperature", sensor, fusion, NOW) is None


def test_battery_and_link():
    assert c.check_battery(15).method == "battery"
    assert c.check_battery(80) is None and c.check_battery(None) is None
    assert c.check_link(12).method == "link"
    assert c.check_link(120) is None


def minutes(m):
    return NOW - timedelta(minutes=m)


def test_pir_motion_while_radar_sees_nobody():
    pir = [minutes(100), minutes(60), minutes(10)]
    radar = [(minutes(m), False) for m in range(115, 0, -5)]
    found = c.check_pir_radar(pir, radar, NOW)
    assert found and found.anomaly.method == "consistency"
    assert c.check_pir_radar(pir, radar[:-1] + [(minutes(1), True)], NOW) is None   # radar też kogoś widział
    assert c.check_pir_radar(pir[:2], radar, NOW) is None                            # za mało wykryć PIR
    assert c.check_pir_radar(pir, [], NOW) is None                                   # radar milczy: to brak danych


def co2_rising(rate):
    return [(minutes(m), 450 + rate * (30 - m)) for m in range(29, 0, -1)]


CLOSED = {"kontaktron-gpio27": [(minutes(120), True)], "okno_samjin": [(minutes(300), True), (minutes(20), True)]}
EMPTY = [(minutes(m), False) for m in range(29, 0, -1)]


def test_co2_rising_fast_in_closed_empty_room():
    found = c.check_co2_empty_room(co2_rising(8), EMPTY, CLOSED, NOW)
    assert found and found.anomaly.method == "consistency" and found.anomaly.score > 7


def test_co2_rule_needs_large_rise_empty_room_and_everything_closed():
    assert c.check_co2_empty_room(co2_rising(2), EMPTY, CLOSED, NOW) is None          # mały wzrost
    occupied = EMPTY[:-1] + [(minutes(1), True)]
    assert c.check_co2_empty_room(co2_rising(8), occupied, CLOSED, NOW) is None       # ktoś był
    door_opened = CLOSED | {"kontaktron-gpio27": [(minutes(120), True), (minutes(15), False), (minutes(14), True)]}
    assert c.check_co2_empty_room(co2_rising(8), EMPTY, door_opened, NOW) is None     # drzwi otwarte w oknie
    window_open = CLOSED | {"okno_samjin": [(minutes(300), False)]}
    assert c.check_co2_empty_room(co2_rising(8), EMPTY, window_open, NOW) is None     # okno otwarte
    unknown = {"kontaktron-gpio27": [(minutes(5), True)]}                              # brak stanu sprzed okna
    assert c.check_co2_empty_room(co2_rising(8), EMPTY, unknown, NOW) is None
    assert c.check_co2_empty_room(co2_rising(8), EMPTY, {}, NOW) is None               # bez kontaktronów nie wiemy


def test_presence_stuck_for_a_day():
    states = [(NOW - timedelta(hours=24) + timedelta(minutes=5 * i), True) for i in range(1, 288)]
    found = c.check_presence_stuck(states, NOW)
    assert found and found.anomaly.method == "stuck"
    states[100] = (states[100][0], False)
    assert c.check_presence_stuck(states, NOW) is None
    assert c.check_presence_stuck(states[200:], NOW) is None                           # za krótka historia
