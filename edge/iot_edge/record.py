# rekord kanoniczny (jak SenML, RFC 8428) i tematy MQTT
from datetime import datetime, timezone

SCHEMA = "iot.measurement/v1"


def utc_now_iso() -> str:
    # np. 2026-11-01T22:15:02.481Z
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def measurement(*, device_id, sensor_type, location, quantity, value, unit, ts_event, seq,
                adapter, protocol, raw, uncertainty=None, flags=(), kind="measurement") -> dict:
    # suspect z flag adaptera, ostateczna ocena w walidacji na serwerze
    flags = list(flags)
    return {
        "schema": SCHEMA,
        "kind": kind,
        "device_id": device_id,
        "sensor_type": sensor_type,
        "location": location,
        "quantity": quantity,
        "value": value,
        "unit": unit,
        "ts_event": ts_event,
        "ts_ingest": utc_now_iso(),
        "seq": seq,
        "quality": {
            "status": "suspect" if flags else "good",
            "flags": flags,
            "uncertainty": uncertainty,
        },
        "source": {"adapter": adapter, "protocol": protocol, "raw": str(raw)},
    }


def data_topic(location: str, device_id: str, quantity: str) -> str:
    return f"iot/v1/{location}/{device_id}/{quantity}"


def status_topic(location: str, adapter: str) -> str:
    # retain + Last Will
    return f"iot/v1/{location}/{adapter}/status"


def meta_topic(location: str, device_id: str) -> str:
    # retain, poza iot/v1/# (bez walidacji)
    return f"iot/meta/v1/{location}/{device_id}"


def command_topic(location: str, actuator: str) -> str:
    # serwer -> RPi, poza iot/v1/#
    return f"iot/cmd/v1/{location}/{actuator}"


def ack_topic(location: str, actuator: str) -> str:
    # RPi -> serwer
    return f"iot/ack/v1/{location}/{actuator}"
