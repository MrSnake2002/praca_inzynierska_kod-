import pytest
import yaml

from iot_edge import registry
from iot_edge.registry import RegistryError, parse


def test_real_file_is_valid(reg):
    ids = {d.id for d in reg.devices}
    assert {"dht22-gpio17", "am2302-gpio5", "kontaktron-gpio27",
            "sen0159-a1", "yl83-a1", "powietrze_aqara", "okno_samjin"} <= ids
    assert "bariera-gpio22" not in ids  # wyłączona (enabled: false)
    assert "ds18b20-{dir}" not in ids
    assert {"mmwave_zym100", "pir_sonoff"} <= ids
    assert all(d.location == "pokoj" for d in reg.devices)
    assert {d.source_type for d in reg.devices} == {"file", "gpio", "serial", "mqtt"}


def one(text: str, location="pokoj"):
    return parse(yaml.safe_load(text), location).devices[0]


def errors(text: str) -> str:
    with pytest.raises(RegistryError) as e:
        parse(yaml.safe_load(text))
    return str(e.value)


def test_defaults_and_path_shorthand():
    d = one("""
devices:
  - id: rpi-cpu
    sensor_type: BCM2711
    source: {type: file, path: /sys/class/thermal/thermal_zone0/temp}
    channels: [{quantity: cpu_temperature, unit: Cel, field: value, expr: "x / 1000"}]
""", location="kuchnia")
    assert d.location == "kuchnia"
    assert d.protocol == "file"
    assert d.source["dir"] == "/sys/class/thermal/thermal_zone0"
    assert d.source["files"] == {"value": "temp"}
    assert d.source["period_s"] == 10.0
    assert d.channels[0].kind == "measurement"


def test_disabled_device_is_skipped():
    reg = parse(yaml.safe_load("""
devices:
  - {id: a, enabled: false, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v}]}
"""))
    assert reg.devices == []


@pytest.mark.parametrize("entry, message", [
    ("{id: A-B, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v}]}", "id musi"),
    ("{id: a, sensor_type: x, source: {type: modbus}, channels: [{quantity: q, field: v}]}", "source.type"),
    ("{id: a, sensor_type: x, source: {type: gpio}, channels: [{quantity: q, field: v}]}", "wymaga klucza 'pin'"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: t, qos: 2}, channels: [{quantity: q, field: v}]}",
     "nieznany klucz źródła"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q}]}", "podaj 'field'"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v, unti: C}]}",
     "nieznany klucz 'unti'"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, expr: 'x.y'}]}",
     "niedozwolona"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v, range: [5, 1]}]}",
     "range"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: 'z/+'}, channels: [{quantity: q, field: v}]}", "dokładny"),
    ("{id: a, sensor_type: x, source: {type: mqtt, topic: t}, channels: []}", "channels"),
    ("{id: '{dir}', sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v}]}",
     "tylko ze źródłem file"),
])
def test_errors(entry, message):
    assert message in errors(f"devices:\n  - {entry}\n")


def test_duplicate_id_and_quantity():
    text = errors("""
devices:
  - {id: a, sensor_type: x, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v}, {quantity: q, field: w}]}
  - {id: a, sensor_type: x, source: {type: mqtt, topic: u}, channels: [{quantity: q, field: v}]}
""")
    assert "powtórzone id" in text
    assert "kilku kanałach" in text


def test_serial_port_settings_must_match():
    text = errors("""
devices:
  - {id: a, sensor_type: x, source: {type: serial, port: /dev/ttyUSB0, columns: [n, v]}, channels: [{quantity: q, field: v}]}
  - {id: b, sensor_type: x, source: {type: serial, port: /dev/ttyUSB0, baud: 9600, columns: [n, v]}, channels: [{quantity: q, field: v}]}
""")
    assert "baud różni się" in text


def test_all_errors_reported_at_once():
    text = errors("""
devices:
  - {id: a, source: {type: mqtt, topic: t}, channels: [{quantity: q, field: v}]}
  - {id: b, sensor_type: x, source: {type: gpio, pin: 4, mode: toggle}, channels: [{quantity: q, field: v}]}
""")
    assert "sensor_type" in text and "mode" in text


def test_zigbee_templates(reg):
    bridge = [
        {"friendly_name": "Coordinator", "type": "Coordinator", "definition": None},
        {"friendly_name": "powietrze_aqara", "type": "EndDevice", "definition": {"model": "VOCKQJK11LM"}},
        {"friendly_name": "Czujnik Zalania", "type": "EndDevice",
         "definition": {"model": "SNZB-05", "vendor": "SONOFF", "description": "Water leak",
                        "exposes": [{"property": "water_leak"}, {"property": "battery"},
                                    {"type": "composite", "features": [{"property": "foo"}]}]}},
    ]
    text = registry.zigbee_templates(bridge, reg)
    assert "powietrze_aqara" not in text  # już w rejestrze
    data = yaml.safe_load("devices:\n" + text)
    dev = parse(data).devices[0]
    assert dev.id == "czujnik_zalania"
    assert dev.source["topic"] == "zigbee2mqtt/Czujnik Zalania"
    assert [c.quantity for c in dev.channels] == ["water_leak", "battery"]
    assert "nieznane pole 'foo'" in text
