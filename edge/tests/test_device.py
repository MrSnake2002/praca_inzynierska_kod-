import json

import yaml

from iot_edge.device import DeviceState, changed, lookup
from iot_edge.registry import parse

NOW = "2026-11-02T00:05:20.000Z"


def state(text: str) -> DeviceState:
    dev = parse(yaml.safe_load(text)).devices[0]
    return DeviceState(dev, dev.id, "test-adapter")


RADAR = """
devices:
  - id: radar
    sensor_type: ZY-M100
    source: {type: mqtt, topic: zigbee2mqtt/radar}
    publish: on_change
    heartbeat_s: 300
    channels:
      - {field: presence, quantity: presence, kind: state}
      - {field: target_distance, quantity: target_distance, unit: m}
      - {field: linkquality, quantity: link_quality, unit: "1", deadband: 30}
"""


def test_unchanged_values_wait_for_heartbeat():
    st = state(RADAR)
    payload = {"presence": True, "target_distance": 0.68, "linkquality": 135}
    assert len(st.records(payload, NOW, 0.0)) == 3
    recs = st.records({**payload, "target_distance": 1.21}, NOW, 2.0)
    assert [r["quantity"] for r in recs] == ["target_distance"]
    assert recs[0]["seq"] == 1
    # bez zmiany: brak publikacji, seq stoi
    assert st.records({**payload, "target_distance": 1.21}, NOW, 4.0) == []
    recs = st.records({**payload, "target_distance": 1.21}, NOW, 400.0)
    assert len(recs) == 3
    assert recs[0]["seq"] == 2


def test_deadband():
    st = state(RADAR)
    assert len(st.records({"linkquality": 135}, NOW, 0.0)) == 1
    assert st.records({"linkquality": 150}, NOW, 2.0) == []
    assert st.records({"linkquality": 90}, NOW, 4.0)[0]["value"] == 90


def test_missing_and_null_fields_are_skipped():
    st = state(RADAR)
    assert st.records({"presence": None, "update": {"state": "idle"}}, NOW, 0.0) == []
    assert st.seq == 0


def test_flags_range_and_raw(validate):
    st = state("""
devices:
  - id: ds18b20-x
    sensor_type: DS18B20
    protocol: 1-wire
    source: {type: file, dir: /x, files: {raw: temperature}}
    channels:
      - {quantity: temperature, unit: Cel, field: raw, expr: "x / 1000", uncertainty: 0.5,
         range: [-55, 125], flags: {power_on_reset: "x == 85000"}}
""")
    good = st.records({"raw": 24312}, NOW, 0.0, fields_raw={"raw": "24312"})[0]
    validate(good)
    assert good["value"] == 24.312
    assert good["quality"] == {"status": "good", "flags": [], "uncertainty": 0.5}
    assert good["source"] == {"adapter": "test-adapter", "protocol": "1-wire", "raw": "24312"}
    bad = st.records({"raw": 85000}, NOW, 1.0)[0]
    assert bad["quality"]["status"] == "suspect"
    assert bad["quality"]["flags"] == ["power_on_reset"]
    assert bad["seq"] == 1
    hot = st.records({"raw": 130000}, NOW, 2.0)[0]
    assert hot["quality"]["flags"] == ["out_of_range"]


def test_mqtt_raw_is_single_field_json():
    st = state(RADAR)
    rec = st.records({"presence": True, "linkquality": 100}, NOW, 0.0)[0]
    assert json.loads(rec["source"]["raw"]) == {"presence": True}


def test_expression_errors_skip_channel():
    st = state("""
devices:
  - id: a
    sensor_type: x
    source: {type: mqtt, topic: t}
    channels:
      - {quantity: ratio, field: v, expr: "1 / x"}
      - {quantity: copy, field: v}
      - {quantity: needs_other, expr: "other * 2"}
""")
    recs = st.records({"v": 0}, NOW, 0.0)
    assert [r["quantity"] for r in recs] == ["copy"]


def test_lookup_nested():
    assert lookup({"update": {"state": "idle"}}, "update.state") == "idle"


def test_changed():
    assert changed(135, 136, 0) and not changed(135, 150, 30) and changed(135, 165, 30)
    assert changed(True, False, 0) and not changed("good", "good", 0)
