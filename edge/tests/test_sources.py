import dataclasses
import json

import pytest

from iot_edge.sources import command, file, gpio, mqtt, parse_scalar, serial

NOW = "2026-11-02T00:05:20.000Z"


def dev(reg, device_id):
    return next(d for d in reg.devices if d.id == device_id)


def with_source(device, **changes):
    return dataclasses.replace(device, source={**device.source, **changes})


def by_quantity(records):
    return {r["quantity"]: r for r in records}


# file

@pytest.fixture
def w1(tmp_path):
    # fałszywy /sys/bus/w1/devices
    for name, raw in [("28-3ce10457ecad", "24312\n"), ("28-0000aabbccdd", "85000\n")]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "temperature").write_text(raw)
    (tmp_path / "w1_bus_master1").mkdir()
    return tmp_path


def test_ds18b20_one_device_per_probe(entry, w1, ctx, validate):
    d = with_source(entry("ds18b20-{dir}"), dir=str(w1 / "28-*"))
    assert [i for i, _ in file.instances(d)] == ["ds18b20-28-0000aabbccdd", "ds18b20-28-3ce10457ecad"]
    for device_id, path in file.instances(d):
        fields, raw = file.read_fields(path, d.source["files"])
        ctx.emit(ctx.state(d, device_id), fields, NOW, fields_raw=raw)
    recs = {r["device_id"]: r for _, r in ctx.publisher.records}
    good = recs["ds18b20-28-3ce10457ecad"]
    validate(good)
    assert (good["value"], good["unit"], good["sensor_type"]) == (24.312, "Cel", "DS18B20")
    assert good["source"]["raw"] == "24312"
    assert good["source"]["protocol"] == "1-wire"
    assert recs["ds18b20-28-0000aabbccdd"]["quality"]["flags"] == ["power_on_reset"]
    assert "iot/meta/v1/pokoj/ds18b20-28-3ce10457ecad" in ctx.publisher.meta


@pytest.fixture
def iio(tmp_path):
    # fałszywy /sys/bus/iio/devices: DHT22 GPIO17, AM2302 GPIO5
    for n, name, t, h in [(0, "dht11@5\0\n", "21500", "50100"), (1, "dht11@11\n", "22800", "45200")]:
        d = tmp_path / f"iio:device{n}"
        d.mkdir()
        (d / "name").write_text(name)
        (d / "in_temp_input").write_text(t + "\n")
        (d / "in_humidityrelative_input").write_text(h + "\n")
    return tmp_path


def test_dht_selected_by_pin_name(reg, iio, ctx, validate):
    d = with_source(dev(reg, "dht22-gpio17"), dir=str(iio / "iio:device*"))
    [(device_id, path)] = file.instances(d)
    assert (device_id, path.name) == ("dht22-gpio17", "iio:device1")
    fields, raw = file.read_with_retry(path, d.source)
    recs = by_quantity(ctx.emit(ctx.state(d), fields, NOW, fields_raw=raw))
    for r in recs.values():
        validate(r)
    assert recs["temperature"]["value"] == 22.8
    assert recs["humidity"]["value"] == 45.2
    assert recs["humidity"]["quality"]["uncertainty"] == 2.0
    assert recs["temperature"]["seq"] == recs["humidity"]["seq"] == 0


def test_dht_retry_then_fail(reg, iio, monkeypatch):
    d = with_source(dev(reg, "am2302-gpio5"), dir=str(iio / "iio:device*"), retry_delay_s=0)
    [(_, path)] = file.instances(d)
    (path / "in_temp_input").unlink()
    with pytest.raises(OSError):
        file.read_with_retry(path, d.source)


def test_missing_dir_gives_no_instances(reg, tmp_path):
    d = with_source(dev(reg, "dht22-gpio17"), dir=str(tmp_path / "nic*"))
    assert file.instances(d) == []


# serial

@pytest.fixture
def arduino(reg, ctx):
    devs = [dev(reg, "sen0159-a1"), dev(reg, "yl83-a1")]
    return serial.PortReader(devs[0].source["port"], devs, ctx)


def test_arduino_line(arduino, validate):
    recs = by_quantity(arduino.handle("A1,16,85000,431,951,1\r\n", 1000.0))
    for r in recs.values():
        validate(r)
        assert r["source"]["raw"] == "A1,16,85000,431,951,1"
        assert r["source"]["protocol"] == "usb-serial-csv"
    co2, level, rain = recs["co2_voltage"], recs["rain_level"], recs["rain"]
    assert (co2["device_id"], co2["unit"]) == ("sen0159-a1", "V")
    assert co2["value"] == pytest.approx(2.1065, abs=1e-4)
    assert (level["device_id"], level["value"]) == ("yl83-a1", pytest.approx(7.0, abs=0.1))
    assert (rain["kind"], rain["value"]) == ("state", False)
    assert co2["ts_event"] == "1970-01-01T00:16:40.000Z"  # millis=85000 odebrane w 1000 s


def test_arduino_wet_comb_means_rain(arduino):
    assert by_quantity(arduino.handle("A1,47,240000,431,570,1", 0.0))["rain"]["value"] is True


@pytest.mark.parametrize("text", ["", "1", "A1,16,85000,431", '{"a": 1}'])
def test_arduino_broken_lines(arduino, text):
    assert arduino.handle(text, 0.0) == []


def test_arduino_other_node_ignored(arduino):
    assert arduino.handle("A2,1,1000,431,951,1", 0.0) == []


def test_arduino_adc_out_of_range_is_suspect(arduino):
    recs = by_quantity(arduino.handle("A1,16,85000,2000,951,1", 0.0))
    assert recs["co2_voltage"]["quality"]["flags"] == ["out_of_range"]


def test_serial_json_format(ctx):
    import yaml
    from iot_edge.registry import parse
    d = parse(yaml.safe_load("""
devices:
  - id: esp-1
    sensor_type: ESP32-BME280
    source: {type: serial, port: /dev/ttyUSB0, format: json, match: {id: esp1}}
    channels: [{quantity: pressure, unit: hPa, field: p}]
""")).devices[0]
    r = serial.PortReader("/dev/ttyUSB0", [d], ctx)
    [rec] = r.handle('{"id": "esp1", "p": 1013.2}', 0.0)
    assert rec["value"] == 1013.2


def test_clock_sync_uses_smallest_delay():
    sync = serial.ClockSync()
    t1, _ = sync.to_wall(5000, 1005.30)
    t2, _ = sync.to_wall(10000, 1010.01)
    assert t1 == pytest.approx(1005.30)
    assert t2 == pytest.approx(1010.01)
    t3, _ = sync.to_wall(15000, 1016.00)
    assert t3 == pytest.approx(1015.01)


def test_clock_sync_detects_reset():
    sync = serial.ClockSync()
    sync.to_wall(85000, 2000.0)
    t, reset = sync.to_wall(5000, 2010.0)
    assert reset
    assert t == pytest.approx(2010.0)


def test_iso():
    assert serial.iso(0.5) == "1970-01-01T00:00:00.500Z"


# mqtt

def test_aqara(reg, ctx, validate):
    payload = {"temperature": 23.4, "humidity": 41.2, "voc": 120, "air_quality": "excellent",
               "battery": 100, "linkquality": 147, "last_seen": "2026-11-02T01:05:18.123+01:00"}
    recs = by_quantity(mqtt.handle(dev(reg, "powietrze_aqara"), ctx, json.dumps(payload).encode(), 0.0))
    assert set(recs) == {"temperature", "humidity", "tvoc", "air_quality", "battery", "link_quality"}
    for r in recs.values():
        validate(r)
        assert r["device_id"] == "powietrze_aqara"
        assert r["sensor_type"] == "VOCKQJK11LM"
        assert r["ts_event"] == "2026-11-02T00:05:18.123Z"
        assert r["source"]["protocol"] == "zigbee"
    assert (recs["tvoc"]["value"], recs["tvoc"]["unit"]) == (120, "[ppb]")
    assert recs["temperature"]["quality"]["uncertainty"] == 0.3
    assert recs["air_quality"]["kind"] == "state"
    assert json.loads(recs["tvoc"]["source"]["raw"]) == {"voc": 120}


def test_window_contact(reg, ctx):
    recs = by_quantity(mqtt.handle(dev(reg, "okno_samjin"), ctx, b'{"contact": false}', 0.0))
    assert (recs["contact_closed"]["kind"], recs["contact_closed"]["value"]) == ("state", False)


def test_mqtt_garbage_and_run_subscribes(reg, ctx):
    d = dev(reg, "okno_samjin")
    assert mqtt.handle(d, ctx, b"not json", 0.0) == []
    ctx.stop.set()
    mqtt.run([d], ctx)
    assert "zigbee2mqtt/okno_samjin" in ctx.publisher.subscriptions


@pytest.mark.parametrize("value, expected", [
    ("2026-11-02T01:05:18+01:00", "2026-11-02T00:05:18.000Z"),
    ("2026-11-02T00:05:18Z", "2026-11-02T00:05:18.000Z"),
    ("2026-11-02T00:05:18", None),
    ("wczoraj", None),
    (1793577918000, "2026-11-02T00:05:18.000Z"),
])
def test_to_utc_iso(value, expected):
    assert mqtt.to_utc_iso(value) == expected


@pytest.mark.parametrize("data, fmt, expected", [
    (b"21.5", "number", {"value": 21.5}), (b"abc", "number", None),
    (b"ON", "text", {"value": "ON"}), (b"[1]", "json", {"value": [1]}),
])
def test_parse_payload(data, fmt, expected):
    assert mqtt.parse_payload(data, fmt) == expected


# gpio, command

def test_gpio_records(reg, ctx, validate):
    import yaml
    from iot_edge.registry import parse
    contact = dev(reg, "kontaktron-gpio27")
    beam = parse(yaml.safe_load("""
devices:
  - {id: bariera-gpio22, sensor_type: ir-beam, protocol: gpio,
     source: {type: gpio, pin: 22, mode: event, trigger: inactive},
     channels: [{quantity: beam_break, kind: event, expr: "true"}]}
""")).devices[0]
    fields, raw = gpio.fields_for(True)
    [c] = ctx.emit(ctx.state(contact), fields, NOW, raw_text=raw)
    validate(c)
    assert (c["quantity"], c["kind"], c["value"], c["source"]["raw"]) == ("door_closed", "state", True, "1")
    fields, raw = gpio.fields_for(False)
    [b] = ctx.emit(ctx.state(beam), fields, NOW, raw_text=raw)
    validate(b)
    assert (b["quantity"], b["kind"], b["value"], b["source"]["raw"]) == ("beam_break", "event", True, "0")


@pytest.mark.parametrize("text, src, expected", [
    ("48.3\n", {"format": "number"}, {"value": 48.3}),
    ("temp=48.3'C\n", {"format": "regex", "pattern": r"temp=(?P<temp>[0-9.]+)"}, {"temp": 48.3}),
    ('{"cpu": 12}', {"format": "json"}, {"cpu": 12}),
    ("brak", {"format": "number"}, None),
])
def test_command_output(text, src, expected):
    assert command.parse_output(text, src) == expected


def test_command_run(ctx):
    import yaml
    from iot_edge.registry import parse
    d = parse(yaml.safe_load("""
devices:
  - id: echo
    sensor_type: test
    source: {type: command, command: "echo 42", period_s: 1}
    channels: [{quantity: answer, field: value}]
""")).devices[0]
    publish = ctx.publisher.publish
    ctx.publisher.publish = lambda t, r: (publish(t, r), ctx.stop.set())  # jeden obieg i koniec
    command.run([d], ctx)
    assert ctx.publisher.records[0][1]["value"] == 42


@pytest.mark.parametrize("text, expected", [("24312\n", 24312), ("22.5", 22.5), ("dht11@11\0\n", "dht11@11")])
def test_parse_scalar(text, expected):
    assert parse_scalar(text) == expected


def test_gpio_state_watch_fixes_missed_edge_and_repeats_state():
    w = gpio.StateWatch(heartbeat_s=300)
    w.mark(True, 0.0)
    assert w.check(True, 1.0) is None
    assert w.check(False, 2.0) is None          # pierwsza rozbieżność: może to drganie styków
    assert w.check(True, 3.0) is None           # wróciło: nic nie publikujemy
    assert w.check(False, 4.0) is None
    assert w.check(False, 5.0) == "missed"      # utrzymana rozbieżność: zgubione przerwanie
    w.mark(False, 5.0)
    assert w.check(False, 304.0) is None
    assert w.check(False, 305.0) == "heartbeat"


class FakeSerial:
    def __init__(self):
        self.lines: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.lines.append(data)


def test_serial_commands_and_ack(arduino, ctx):
    pub = ctx.publisher
    assert set(pub.subscriptions) == {"iot/cmd/v1/pokoj/wentylator", "iot/cmd/v1/pokoj/alarm_okna"}
    # port zamknięty: ack z błędem, stan zapamiętany
    pub.subscriptions["iot/cmd/v1/pokoj/wentylator"]("t", b'{"id": 7, "action": "on"}')
    topic, ack = pub.records[-1]
    assert topic == "iot/ack/v1/pokoj/wentylator" and ack["ok"] is False and ack["id"] == 7
    # po otwarciu stan wysłany ponownie
    arduino.ser = FakeSerial()
    arduino.resend_all()
    assert arduino.ser.lines == [b"C,7,F,1\n"]
    pub.subscriptions["iot/cmd/v1/pokoj/alarm_okna"]("t", b'{"id": 8, "action": "off"}')
    assert arduino.ser.lines[-1] == b"C,8,B,0\n"
    # odpowiedź Arduino -> ack, bez pomiarów
    assert arduino.handle("K,7,F,1\r\n", 1000.0) == []
    topic, ack = pub.records[-1]
    assert topic == "iot/ack/v1/pokoj/wentylator"
    assert (ack["id"], ack["state"], ack["ok"]) == (7, "on", True)
    # złe polecenie pomijane
    n = len(arduino.ser.lines)
    pub.subscriptions["iot/cmd/v1/pokoj/wentylator"]("t", b'{"id": 9, "action": "blink"}')
    assert len(arduino.ser.lines) == n
