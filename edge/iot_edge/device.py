import json
import logging
import math

from . import record
from .expr import MissingVariable
from .registry import Channel, Device

log = logging.getLogger(__name__)


def lookup(fields: dict, path: str):
    
    if path in fields:
        return fields[path]
    value = fields
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(path)
        value = value[part]
    return value


def changed(old, new, deadband: float) -> bool:
    numeric = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (old, new))
    if numeric and deadband:
        return abs(new - old) >= deadband
    return old != new


class DeviceState:

    def __init__(self, device: Device, device_id: str, adapter: str):
        self.device = device
        self.device_id = device_id
        self.adapter = adapter
        self.seq = 0
        self._last: dict[str, tuple[object, float]] = {}
        self._warned: set[str] = set()

    def _warn_once(self, key: str, msg: str, *args) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(msg, *args)

    def _value(self, ch: Channel, fields: dict):
        # (wartość, zmienne) albo (None, None)
        variables = dict(fields)
        if ch.field is not None:
            try:
                x = lookup(fields, ch.field)
            except KeyError:
                return None, None  
            if x is None:
                return None, None
            variables["x"] = x
            if ch.expr is None:
                return x, variables
        try:
            return ch.expr(variables), variables
        except MissingVariable as e:
            if ch.field is None:
                self._warn_once(f"miss:{ch.quantity}", "%s/%s: brak pola %s w odczycie (dostępne: %s)",
                                self.device_id, ch.quantity, e, ", ".join(sorted(fields)))
            return None, None
        except (ArithmeticError, ValueError, TypeError) as e:
            log.warning("%s/%s: nie udało się policzyć %s: %s", self.device_id, ch.quantity, ch.expr.text, e)
            return None, None

    def records(self, fields: dict, ts_event: str, now_s: float, raw_text: str = "",
                fields_raw: dict | None = None) -> list[dict]:
        dev = self.device
        out = []
        for ch in dev.channels:
            value, variables = self._value(ch, fields)
            if value is None:
                continue
            if isinstance(value, float):
                if not math.isfinite(value):
                    log.warning("%s/%s: wartość %s pominięta", self.device_id, ch.quantity, value)
                    continue
                if ch.decimals is not None:
                    value = round(value, ch.decimals)
            elif not isinstance(value, (int, bool, str)):
                self._warn_once(f"type:{ch.quantity}", "%s/%s: nieobsługiwany typ wartości %r",
                                self.device_id, ch.quantity, value)
                continue
            if dev.publish == "on_change":
                last = self._last.get(ch.quantity)
                if last and not changed(last[0], value, ch.deadband) and now_s - last[1] < dev.heartbeat_s:
                    continue
                self._last[ch.quantity] = (value, now_s)

            flags = []
            numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
            if ch.range and numeric and not ch.range[0] <= value <= ch.range[1]:
                flags.append("out_of_range")
            variables["value"] = value
            for name, check in ch.flags:
                try:
                    if check(variables):
                        flags.append(name)
                except (MissingVariable, ArithmeticError, ValueError, TypeError) as e:
                    self._warn_once(f"flag:{ch.quantity}:{name}", "%s/%s: flaga %s: %s",
                                    self.device_id, ch.quantity, name, e)

            if fields_raw is not None and ch.field in fields_raw:
                raw = fields_raw[ch.field]
            elif dev.source_type == "mqtt" and ch.field is not None:
                raw = json.dumps({ch.field: variables["x"]}, ensure_ascii=False)
            else:
                raw = raw_text
            out.append(record.measurement(
                kind=ch.kind,
                device_id=self.device_id,
                sensor_type=dev.sensor_type,
                location=dev.location,
                quantity=ch.quantity,
                value=value,
                unit=ch.unit,
                ts_event=ts_event,
                seq=self.seq,
                adapter=self.adapter,
                protocol=dev.protocol,
                raw=raw,
                uncertainty=ch.uncertainty,
                flags=flags,
            ))
        if out:
            self.seq += 1
        return out
