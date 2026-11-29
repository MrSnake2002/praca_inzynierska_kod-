import json
from math import isclose, sqrt

from analytics.fusion import Reading, consistent, fuse, weighted_mean
from analytics.presence import Evidence, probability


def test_weighted_mean_equal_sigmas_is_plain_mean():
    value, sigma = weighted_mean([Reading("a", 20.0, 0.5), Reading("b", 21.0, 0.5)])
    assert isclose(value, 20.5)
    assert isclose(sigma, 0.5 / sqrt(2))


def test_weighted_mean_prefers_precise_sensor():
    value, _ = weighted_mean([Reading("dokladny", 20.0, 0.3), Reading("zgrubny", 22.0, 1.0)])
    assert 20.0 < value < 20.5  # waga 1/0.09 vs 1/1


def test_fusion_reduces_uncertainty():
    result = fuse([Reading("a", 19.7, 0.5), Reading("b", 19.7, 0.5), Reading("c", 20.1, 0.3)])
    assert result.sigma < 0.3
    assert not result.rejected


def test_fusion_rejects_faulty_sensor():
    result = fuse([Reading("a", 19.7, 0.5), Reading("b", 19.8, 0.5), Reading("c", 20.1, 0.3),
                   Reading("zepsuty", 35.0, 0.5)])
    assert [r.device_id for r in result.rejected] == ["zepsuty"]
    assert 19.7 <= result.value <= 20.1


def test_fusion_rejects_faulty_precise_sensor():
    # zły czujnik z małą sigma nie wygrywa z dwoma zgodnymi
    result = fuse([Reading("a", 20.0, 0.5), Reading("b", 20.2, 0.5), Reading("zly", 25.0, 0.1)])
    assert [r.device_id for r in result.rejected] == ["zly"]


def test_two_sensors_are_never_rejected():
    result = fuse([Reading("a", 20.0, 0.5), Reading("b", 30.0, 0.5)])
    assert not result.rejected
    assert not consistent(*result.used)


def test_fusion_without_readings():
    assert fuse([]) is None
    assert fuse([Reading("a", 20.0, 0.0)]) is None


def test_presence_radar_dominates_pir():
    p_still, _ = probability([Evidence("radar", "presence", True), Evidence("pir", "occupancy", False)])
    p_empty, _ = probability([Evidence("radar", "presence", False), Evidence("pir", "occupancy", False)])
    assert p_still > 0.5  # osoba siedzi bez ruchu: radar ją widzi, PIR nie
    assert p_empty < 0.1


def test_presence_events_raise_probability():
    base, _ = probability([Evidence("radar", "presence", False)])
    with_door, contrib = probability([Evidence("radar", "presence", False), Evidence("kontaktron", "door_change", True)])
    assert with_door > base
    assert "kontaktron:door_change" in contrib


# zamknięty pokój
from datetime import datetime, timedelta, timezone  # noqa: E402

from analytics.presence import closed_since, sealed_room  # noqa: E402

NOW = datetime(2026, 11, 2, 14, 0, tzinfo=timezone.utc)


def door(*changes):
    # (minuty temu, zamknięte)
    return [(NOW - timedelta(minutes=m), c) for m, c in changes]


def test_closed_since_finds_last_closing():
    rows = door((60, True), (30, False), (20, True), (10, True))  # heartbeat powtarza stan
    assert closed_since(rows) == NOW - timedelta(minutes=20)
    assert closed_since(door((5, False))) is None
    assert closed_since([]) is None


def test_sealed_room_keeps_person_inside():
    rows = door((30, False), (20, True))
    e = sealed_room("drzwi", rows, [NOW - timedelta(minutes=15)], NOW)
    assert e.kind == "sealed_occupied"
    # osoba nieruchoma: radar i PIR jej teraz nie widzą, ale drzwi się nie otwierały
    p, _ = probability([Evidence("radar", "presence", False), Evidence("pir", "occupancy", False), e])
    assert p > 0.5


def test_sealed_room_stays_empty():
    rows = door((30, False), (20, True))
    # wykrycie tuż po zamknięciu się nie liczy
    e = sealed_room("drzwi", rows, [NOW - timedelta(minutes=19, seconds=30)], NOW)
    assert e.kind == "sealed_empty"
    p, _ = probability([Evidence("pir", "occupancy", True), e])  # pojedynczy fałszywy alarm PIR
    assert p < 0.5


def test_no_sealed_evidence_right_after_closing_or_when_open():
    assert sealed_room("drzwi", door((1, True)), [], NOW) is None
    assert sealed_room("drzwi", door((10, True), (5, False)), [], NOW) is None


# wybór wielkości
from analytics.fusion import fuse_unweighted  # noqa: E402
from analytics.main import fusable_quantities, fuse_quantity  # noqa: E402


def row(device, quantity, value, unit="lx", sigma=None, minutes=1, kind="measurement", status="good"):
    return {"device_id": device, "quantity": quantity, "kind": kind, "ts": NOW - timedelta(minutes=minutes),
            "value_num": value, "value_bool": None, "uncertainty": sigma, "quality_status": status, "unit": unit}


def test_fusable_quantities_found_from_data():
    rows = [row("radar", "illuminance", 120), row("aqara", "illuminance", 140),   # dwa urządzenia: fuzja
            row("aqara", "tvoc", 300, "[ppb]"),                                      # jedno: nie
            row("dht", "temperature", 20.0, "Cel", 0.5),                             # zawsze
            row("aqara", "battery", 90, "%"), row("pir", "battery", 80, "%"),        # parametr urządzenia
            row("stary", "tvoc", 200, "[ppb]", minutes=60)]                          # nieaktualny
    assert fusable_quantities(rows, NOW) == ["illuminance", "temperature"]


def test_fuse_quantity_without_uncertainty():
    r = fuse_quantity([row("radar", "illuminance", 100), row("aqara", "illuminance", 120)], "illuminance", NOW)
    assert r["value_num"] == 110
    assert r["uncertainty"] == 10  # s = 14.14, s / sqrt(2) = 10
    assert r["flags"] == ["no_uncertainty"] and r["status"] == "good"


def test_fuse_quantity_assumes_sigma_for_missing():
    r = fuse_quantity([row("a", "temperature", 20.0, "Cel", 0.5), row("b", "temperature", 20.4, "Cel")],
                      "temperature", NOW)
    assert isclose(r["value_num"], 20.2)
    assert r["flags"] == ["assumed_sigma:b"] and r["status"] == "good"


def test_fuse_quantity_uses_most_common_unit():
    rows = [row("a", "temperature", 20.0, "Cel", 0.5), row("b", "temperature", 20.2, "Cel", 0.5),
            row("c", "temperature", 68.0, "[degF]", 0.5)]
    r = fuse_quantity(rows, "temperature", NOW)
    assert r["unit"] == "Cel" and set(json.loads(r["raw"])["used"]) == {"a", "b"}


def test_unweighted_rejects_outlier():
    result = fuse_unweighted([Reading("a", 100, 0), Reading("b", 104, 0), Reading("c", 102, 0),
                              Reading("zly", 900, 0)])
    assert [r.device_id for r in result.rejected] == ["zly"]
    assert isclose(result.value, 102)


# światło
from analytics.presence import light_switched  # noqa: E402


def lux(*points):
    # (minuty temu, lx)
    return [(NOW - timedelta(minutes=m), v) for m, v in points]


def test_light_switch_on_detected():
    assert light_switched(lux((6, 5.0), (1, 180.0)), NOW - timedelta(minutes=2))
    assert light_switched(lux((5, 200.0), (1, 8.0)), NOW - timedelta(minutes=2))  # wyłączenie


def test_light_slow_or_small_changes_ignored():
    since = NOW - timedelta(minutes=2)
    assert not light_switched(lux((6, 300.0), (1, 340.0)), since)       # mała zmiana względna (dzień)
    assert not light_switched(lux((6, 2.0), (1, 20.0)), since)          # mała zmiana bezwzględna
    assert not light_switched(lux((40, 5.0), (1, 180.0)), since)        # długa przerwa: zmiana powolna
    assert not light_switched(lux((10, 5.0), (8, 180.0), (1, 175.0)), since)  # skok dawno temu
    assert not light_switched(lux((1, 180.0)), since)


def test_light_raises_presence():
    from analytics.main import fuse_presence

    rows = [{"device_id": "radar", "quantity": "presence", "value_bool": False, "ts": NOW - timedelta(minutes=1)}]
    light = [{"device_id": "radar", "ts": t, "value_num": v} for t, v in lux((6, 5.0), (1, 180.0))]
    base = fuse_presence(rows, [], NOW)[0]["value_num"]
    out = fuse_presence(rows, [], NOW, light=light)
    assert out[0]["value_num"] > base
    assert "radar:light_change" in out[0]["raw"]
    assert fuse_presence([], [], NOW, light=light) == []  # samo światło nie tworzy wyniku
