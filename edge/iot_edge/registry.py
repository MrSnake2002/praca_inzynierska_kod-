# sprawdzenie: python -m iot_edge.registry
# szablony Zigbee: python -m iot_edge.registry zigbee
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .expr import Expr, ExprError

DEFAULT_FILE = Path(__file__).resolve().parents[1] / "config" / "devices.yaml"
KINDS = ("measurement", "state", "event")
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

# nazwa -> domyślna (REQUIRED = obowiązkowy)
REQUIRED = object()
SOURCES = {
    # sysfs: 1-Wire, IIO, CPU
    "file": {"type": REQUIRED, "path": None, "dir": None, "files": None, "where": None,
             "period_s": 10.0, "retries": 1, "retry_delay_s": 2.0},
    # kontaktron, bariera IR, PIR
    "gpio": {"type": REQUIRED, "pin": REQUIRED, "pull_up": True, "bounce_s": 0.05,
             "mode": "state", "trigger": "active"},
    # Arduino/ESP po USB
    "serial": {"type": REQUIRED, "port": REQUIRED, "baud": 115200, "format": "csv",
               "columns": None, "match": None, "millis_field": None, "seq_field": None,
               "actuators": None},
    # Zigbee2MQTT, ESPHome, Tasmota
    "mqtt": {"type": REQUIRED, "topic": REQUIRED, "format": "json", "ts_field": None},
    # np. vcgencmd
    "command": {"type": REQUIRED, "command": REQUIRED, "format": "number", "pattern": None,
                "period_s": 60.0, "timeout_s": 10.0},
}
DEVICE_KEYS = {"id", "sensor_type", "location", "protocol", "source", "channels",
               "publish", "heartbeat_s", "enabled", "description"}
CHANNEL_KEYS = {"quantity", "unit", "kind", "field", "expr", "uncertainty", "range", "flags",
                "deadband", "decimals", "description"}
# wspólne dla urządzeń na jednym porcie
SERIAL_PORT_KEYS = ("baud", "format", "columns", "millis_field", "seq_field")


class RegistryError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Channel:
    quantity: str
    unit: str | None = None
    kind: str = "measurement"
    field: str | None = None
    expr: Expr | None = None
    uncertainty: float | None = None
    range: tuple[float, float] | None = None
    flags: tuple[tuple[str, Expr], ...] = ()
    deadband: float = 0.0
    decimals: int | None = None


@dataclass(frozen=True)
class Device:
    id: str                      # może zawierać {dir} (jedno urządzenie na pasujący katalog)
    sensor_type: str
    location: str
    protocol: str
    source: dict
    channels: tuple[Channel, ...]
    publish: str = "always"      # always | on_change
    heartbeat_s: float = 300.0
    description: str = ""

    @property
    def source_type(self) -> str:
        return self.source["type"]

    @property
    def is_template(self) -> bool:
        return "{dir}" in self.id

    def meta(self, device_id: str) -> dict:
        # retained, dla rejestru na serwerze
        return {
            "device_id": device_id,
            "sensor_type": self.sensor_type,
            "location": self.location,
            "protocol": self.protocol,
            "source": {k: v for k, v in self.source.items() if v is not None},
            "description": self.description,
            "channels": [
                {"quantity": c.quantity, "unit": c.unit, "kind": c.kind, "uncertainty": c.uncertainty,
                 "range": list(c.range) if c.range else None}
                for c in self.channels
            ],
        }


@dataclass
class Registry:
    devices: list[Device] = field(default_factory=list)

    def by_source(self, source_type: str) -> list[Device]:
        return [d for d in self.devices if d.source_type == source_type]


def _number(value, where: str, errors: list[str], minimum: float | None = None):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
        errors.append(f"{where}: oczekiwano liczby, jest {value!r}")
        return None
    if minimum is not None and value < minimum:
        errors.append(f"{where}: wartość musi być >= {minimum}")
    return value


def _expr(text, where: str, errors: list[str]) -> Expr | None:
    try:
        return Expr(text)
    except ExprError as e:
        errors.append(f"{where}: {e}")
        return None


def _parse_channel(raw, where: str, errors: list[str]) -> Channel | None:
    if not isinstance(raw, dict):
        errors.append(f"{where}: kanał musi być słownikiem (quantity, unit, ...)")
        return None
    for key in raw.keys() - CHANNEL_KEYS:
        errors.append(f"{where}: nieznany klucz {key!r} (dozwolone: {', '.join(sorted(CHANNEL_KEYS))})")
    quantity = raw.get("quantity")
    if not isinstance(quantity, str) or not quantity:
        errors.append(f"{where}: brak 'quantity' (nazwa wielkości, np. temperature)")
        return None
    where = f"{where} ({quantity})"
    kind = raw.get("kind", "measurement")
    if kind not in KINDS:
        errors.append(f"{where}: kind musi być jednym z {KINDS}")
    fld, expr_text = raw.get("field"), raw.get("expr")
    if fld is None and expr_text is None:
        errors.append(f"{where}: podaj 'field' (pole źródła) albo 'expr' (wyrażenie)")
    expr = _expr(expr_text, where, errors) if expr_text is not None else None
    rng = raw.get("range")
    if rng is not None:
        if (not isinstance(rng, list) or len(rng) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in rng) or rng[0] > rng[1]):
            errors.append(f"{where}: range to [min, max], np. [-40, 80]")
            rng = None
        else:
            rng = (rng[0], rng[1])
    flags = []
    raw_flags = raw.get("flags") or {}
    if not isinstance(raw_flags, dict):
        errors.append(f"{where}: flags to słownik nazwa_flagi: wyrażenie")
    else:
        for name, text in raw_flags.items():
            e = _expr(text, f"{where} flaga {name}", errors)
            if e:
                flags.append((str(name), e))
    decimals = raw.get("decimals")
    if decimals is not None and (isinstance(decimals, bool) or not isinstance(decimals, int)):
        errors.append(f"{where}: decimals musi być liczbą całkowitą")
        decimals = None
    return Channel(
        quantity=quantity,
        unit=raw.get("unit"),
        kind=kind,
        field=str(fld) if fld is not None else None,
        expr=expr,
        uncertainty=_number(raw.get("uncertainty"), f"{where} uncertainty", errors, 0),
        range=rng,
        flags=tuple(flags),
        deadband=_number(raw.get("deadband", 0.0), f"{where} deadband", errors, 0) or 0.0,
        decimals=decimals,
    )


def _parse_source(raw, where: str, errors: list[str]) -> dict | None:
    if not isinstance(raw, dict) or raw.get("type") not in SOURCES:
        errors.append(f"{where}: source.type musi być jednym z: {', '.join(SOURCES)}")
        return None
    spec = SOURCES[raw["type"]]
    for key in raw.keys() - spec.keys():
        errors.append(f"{where}: nieznany klucz źródła {raw['type']}: {key!r} "
                      f"(dozwolone: {', '.join(sorted(spec))})")
    src = {}
    for key, default in spec.items():
        if key in raw:
            src[key] = raw[key]
        elif default is REQUIRED:
            errors.append(f"{where}: źródło {raw['type']} wymaga klucza {key!r}")
            return None
        else:
            src[key] = default
    t = src["type"]
    if t == "file":
        if src["path"]:
            if src["dir"] or src["files"]:
                errors.append(f"{where}: podaj 'path' albo 'dir' z 'files', nie oba")
            p = Path(src["path"])
            src["dir"], src["files"] = str(p.parent), {"value": p.name}
        elif not src["dir"] or not isinstance(src["files"], dict) or not src["files"]:
            errors.append(f"{where}: źródło file wymaga 'path' albo 'dir' i 'files' (pole: plik)")
        if src["where"] is not None and not isinstance(src["where"], dict):
            errors.append(f"{where}: where to słownik plik: oczekiwana treść")
        _number(src["period_s"], f"{where} period_s", errors, 0.1)
    elif t == "gpio":
        if isinstance(src["pin"], bool) or not isinstance(src["pin"], int):
            errors.append(f"{where}: pin to numer GPIO (BCM), np. 27")
        if src["mode"] not in ("state", "event"):
            errors.append(f"{where}: mode to state (publikuj stan) albo event (tylko zdarzenie)")
        if src["trigger"] not in ("active", "inactive"):
            errors.append(f"{where}: trigger to active albo inactive")
    elif t == "serial":
        if src["format"] not in ("csv", "json"):
            errors.append(f"{where}: format portu szeregowego to csv albo json")
        if src["format"] == "csv" and (not isinstance(src["columns"], list) or not src["columns"]):
            errors.append(f"{where}: format csv wymaga listy 'columns' (nazwy kolumn)")
        if src["match"] is not None and not isinstance(src["match"], dict):
            errors.append(f"{where}: match to słownik kolumna: wartość")
        acts = src["actuators"]
        if acts is not None and (not isinstance(acts, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and v and "," not in v for k, v in acts.items())):
            errors.append(f"{where}: actuators to słownik nazwa: kod (np. wentylator: F), kod bez przecinka")
    elif t == "mqtt":
        if src["format"] not in ("json", "number", "text"):
            errors.append(f"{where}: format to json, number albo text")
        if any(c in str(src["topic"]) for c in "+#"):
            errors.append(f"{where}: temat musi być dokładny (bez + i #), jeden wpis na urządzenie")
    elif t == "command":
        if src["format"] not in ("number", "json", "text", "regex"):
            errors.append(f"{where}: format to number, json, text albo regex")
        if src["format"] == "regex":
            try:
                re.compile(src["pattern"] or "")
            except re.error as e:
                errors.append(f"{where}: błędny pattern: {e}")
            if not src["pattern"]:
                errors.append(f"{where}: format regex wymaga 'pattern' z nazwanymi grupami (?P<pole>...)")
        _number(src["period_s"], f"{where} period_s", errors, 1)
    return src


def parse(data, default_location: str = "pokoj") -> Registry:
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("devices"), list):
        raise RegistryError(["plik musi zawierać listę 'devices:'"])
    defaults = data.get("defaults") or {}
    location = defaults.get("location", default_location)
    devices: list[Device] = []
    seen: dict[str, str] = {}
    for i, raw in enumerate(data["devices"], 1):
        where = f"urządzenie nr {i}"
        if not isinstance(raw, dict):
            errors.append(f"{where}: wpis musi być słownikiem")
            continue
        if "id" in raw:
            where = f"urządzenie {raw['id']!r}"
        if raw.get("enabled", True) is False:
            continue
        for key in raw.keys() - DEVICE_KEYS:
            errors.append(f"{where}: nieznany klucz {key!r} (dozwolone: {', '.join(sorted(DEVICE_KEYS))})")
        dev_id = raw.get("id")
        if not isinstance(dev_id, str) or not ID_PATTERN.match(dev_id.replace("{dir}", "x")):
            errors.append(f"{where}: id musi składać się z małych liter, cyfr, '-' i '_' "
                          f"(opcjonalnie z {{dir}}), np. dht22-gpio17")
            continue
        if dev_id in seen:
            errors.append(f"{where}: powtórzone id (już użyte w {seen[dev_id]})")
        seen[dev_id] = where
        if not raw.get("sensor_type"):
            errors.append(f"{where}: brak sensor_type (model czujnika, np. DHT22)")
        src = _parse_source(raw.get("source"), where, errors)
        chans_raw = raw.get("channels")
        if not isinstance(chans_raw, list) or not chans_raw:
            errors.append(f"{where}: brak listy 'channels' (co najmniej jeden kanał)")
            chans_raw = []
        channels = [ch for j, c in enumerate(chans_raw, 1)
                    if (ch := _parse_channel(c, f"{where} kanał {j}", errors))]
        quantities = [c.quantity for c in channels]
        for q in {q for q in quantities if quantities.count(q) > 1}:
            errors.append(f"{where}: wielkość {q!r} występuje w kilku kanałach")
        publish = raw.get("publish", "always")
        if publish not in ("always", "on_change"):
            errors.append(f"{where}: publish to always albo on_change")
        if src is None:
            continue
        if "{dir}" in dev_id and src["type"] != "file":
            errors.append(f"{where}: {{dir}} w id działa tylko ze źródłem file")
        devices.append(Device(
            id=dev_id,
            sensor_type=str(raw.get("sensor_type", "")),
            location=str(raw.get("location", location)),
            protocol=str(raw.get("protocol", src["type"])),
            source=src,
            channels=tuple(channels),
            publish=publish,
            heartbeat_s=_number(raw.get("heartbeat_s", 300.0), f"{where} heartbeat_s", errors, 1) or 300.0,
            description=str(raw.get("description", "")),
        ))
    # jeden port = te same ustawienia
    ports: dict[str, Device] = {}
    for d in devices:
        if d.source_type != "serial":
            continue
        first = ports.setdefault(d.source["port"], d)
        for key in SERIAL_PORT_KEYS:
            if d.source[key] != first.source[key]:
                errors.append(f"urządzenie {d.id!r}: {key} różni się od {first.id!r} na tym samym porcie")
    if errors:
        raise RegistryError(errors)
    return Registry(devices)


def load(path: str | Path | None = None, default_location: str | None = None) -> Registry:
    path = Path(path or os.environ.get("DEVICES_FILE") or DEFAULT_FILE)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise RegistryError([f"nie można odczytać {path}: {e}"]) from None
    except yaml.YAMLError as e:
        raise RegistryError([f"błąd składni YAML w {path}: {e}"]) from None
    return parse(data, default_location or os.environ.get("LOCATION", "pokoj"))


# szablony Zigbee2MQTT

# pole -> (wielkość, jednostka, kind, deadband)
ZIGBEE_FIELDS = {
    "temperature": ("temperature", "Cel", "measurement", 0),
    "humidity": ("humidity", "%", "measurement", 0),
    "voc": ("tvoc", "[ppb]", "measurement", 0),
    "co2": ("co2", "ppm", "measurement", 0),
    "pressure": ("pressure", "hPa", "measurement", 0),
    "illuminance": ("illuminance", "lx", "measurement", 0),
    "target_distance": ("target_distance", "m", "measurement", 0),
    "occupancy": ("occupancy", None, "state", 0),
    "presence": ("presence", None, "state", 0),
    "contact": ("contact_closed", None, "state", 0),
    "water_leak": ("water_leak", None, "state", 0),
    "air_quality": ("air_quality", None, "state", 0),
    "battery": ("battery", "%", "measurement", 0),
    "linkquality": ("link_quality", "1", "measurement", 30),
}


def _exposed(expose: dict) -> list[str]:
    props = [expose["property"]] if expose.get("property") else []
    for feature in expose.get("features") or []:
        props += _exposed(feature)
    return props


def zigbee_templates(bridge_devices: list[dict], registry: Registry, base_topic: str = "zigbee2mqtt") -> str:
    # urządzenia z bridge/devices, których brak w rejestrze
    known = {d.source["topic"] for d in registry.by_source("mqtt")}
    out = []
    for dev in bridge_devices:
        if dev.get("type") == "Coordinator" or not dev.get("definition"):
            continue
        name = dev["friendly_name"]
        topic = f"{base_topic}/{name}"
        if topic in known:
            continue
        definition = dev["definition"]
        props = []
        for expose in definition.get("exposes") or []:
            props += _exposed(expose)
        dev_id = re.sub(r"[^a-z0-9_-]", "_", name.lower())
        lines = [f"  - id: {dev_id}",
                 f"    sensor_type: {definition.get('model')}",
                 f"    description: {definition.get('vendor', '')} {definition.get('description', '')}".rstrip(),
                 "    protocol: zigbee",
                 f"    source: {{type: mqtt, topic: \"{topic}\", ts_field: last_seen}}",
                 "    publish: on_change",
                 "    heartbeat_s: 300",
                 "    channels:"]
        for prop in props:
            if prop in ZIGBEE_FIELDS:
                q, unit, kind, deadband = ZIGBEE_FIELDS[prop]
                line = f"      - {{field: {prop}, quantity: {q}, unit: {yaml.safe_dump(unit).splitlines()[0]}"
                line += f", kind: {kind}" if kind != "measurement" else ""
                line += f", deadband: {deadband}" if deadband else ""
                out_line = line + "}"
                lines.append(out_line)
            else:
                lines.append(f"      # nieznane pole {prop!r}: dopisz quantity i unit, jeśli potrzebne")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def _fetch_bridge_devices(timeout_s: float = 5.0) -> list[dict]:
    import json
    import threading

    import paho.mqtt.client as mqtt

    from . import config

    cfg = config.from_env()
    got: list = []
    done = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
    client.username_pw_set(cfg.mqtt_user, cfg.mqtt_password)
    client.on_connect = lambda c, *_: c.subscribe("zigbee2mqtt/bridge/devices")
    client.on_message = lambda c, u, msg: (got.append(json.loads(msg.payload)), done.set())
    client.connect(cfg.mqtt_host, cfg.mqtt_port)
    client.loop_start()
    done.wait(timeout_s)
    client.loop_stop()
    client.disconnect()
    if not got:
        raise SystemExit("Brak zigbee2mqtt/bridge/devices (czy Zigbee2MQTT działa?)")
    return got[0]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    zigbee = bool(argv) and argv[0] == "zigbee"
    path = argv[1] if zigbee and len(argv) > 1 else (argv[0] if argv and not zigbee else None)
    try:
        reg = load(path)
    except RegistryError as e:
        print("Błędy w rejestrze urządzeń:", file=sys.stderr)
        for err in e.errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    if zigbee:
        text = zigbee_templates(_fetch_bridge_devices(), reg)
        print(text or "# Wszystkie urządzenia Zigbee są już w rejestrze.")
        return 0
    print(f"Rejestr poprawny: {len(reg.devices)} urządzeń")
    for d in reg.devices:
        chans = ", ".join(f"{c.quantity}" + (f" [{c.unit}]" if c.unit else "") for c in d.channels)
        print(f"  {d.source_type:8} {d.id:28} {d.sensor_type:14} {chans}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
