import json
import os
from datetime import datetime
from pathlib import Path

import jsonschema

# lokalnie schemat z katalogu głównego repo
SCHEMA_PATH = Path(os.environ.get("SCHEMA_PATH")
                   or Path(__file__).resolve().parents[3] / "schemas" / "measurement.schema.json")


class Rejected(Exception):
    pass


class Validator:
    def __init__(self, schema_path: Path = SCHEMA_PATH):
        schema = json.loads(Path(schema_path).read_text())
        self._validator = jsonschema.Draft202012Validator(
            schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)

    def parse(self, topic: str, payload: bytes) -> dict:
        try:
            rec = json.loads(payload)
        except ValueError as e:
            raise Rejected(f"to nie jest JSON: {e}") from e
        errors = sorted(self._validator.iter_errors(rec), key=lambda e: list(e.path))
        if errors:
            e = errors[0]
            where = "/".join(map(str, e.path)) or "(rekord)"
            raise Rejected(f"{where}: {e.message}")
        # temat musi zgadzać się z treścią
        expected = f"iot/v1/{rec['location']}/{rec['device_id']}/{rec['quantity']}"
        if topic != expected:
            raise Rejected(f"temat {topic} nie pasuje do rekordu ({expected})")
        return rec


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def to_row(rec: dict) -> dict:
    value = rec["value"]
    # bool przed liczbą (True to też int)
    is_bool = isinstance(value, bool)
    is_num = isinstance(value, (int, float)) and not is_bool
    quality = rec["quality"]
    return {
        "ts": parse_ts(rec["ts_event"]),
        "ts_ingest": parse_ts(rec["ts_ingest"]),
        "location": rec["location"],
        "device_id": rec["device_id"],
        "sensor_type": rec["sensor_type"],
        "quantity": rec["quantity"],
        "kind": rec["kind"],
        "value_num": float(value) if is_num else None,
        "value_bool": value if is_bool else None,
        "value_text": value if isinstance(value, str) else None,
        "unit": rec["unit"],
        "seq": rec["seq"],
        "quality_status": quality["status"],
        "quality_flags": quality["flags"],
        "uncertainty": quality.get("uncertainty"),
        "adapter": rec["source"]["adapter"],
        "protocol": rec["source"]["protocol"],
        "raw": rec["source"]["raw"],
    }
