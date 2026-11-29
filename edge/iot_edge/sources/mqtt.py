# json: pola zagnieżdżone przez kropkę, ts_field = czas z wiadomości
# Zigbee wysyła wszystkie pola naraz -> publish: on_change
import json
import logging
import time
from datetime import datetime, timezone

from .. import record
from ..registry import Device
from . import Context, parse_scalar

log = logging.getLogger(__name__)


def to_utc_iso(value) -> str | None:
    # ISO ze strefą albo epoka ms -> UTC z Z
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 1e11:
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_payload(data: bytes, fmt: str) -> dict | None:
    text = data.decode("utf-8", errors="replace")
    if fmt == "json":
        try:
            payload = json.loads(text)
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else {"value": payload}
    if fmt == "number":
        value = parse_scalar(text)
        return {"value": value} if isinstance(value, (int, float)) else None
    return {"value": text.strip()}


def handle(dev: Device, ctx: Context, data: bytes, now_s: float | None = None) -> list[dict]:
    fields = parse_payload(data, dev.source["format"])
    if fields is None:
        log.warning("%s: pominięto nieczytelną wiadomość z %s", dev.id, dev.source["topic"])
        return []
    ts = to_utc_iso(fields.get(dev.source["ts_field"])) if dev.source["ts_field"] else None
    return ctx.emit(ctx.state(dev), fields, ts or record.utc_now_iso(), raw_text=data.decode("utf-8", "replace"),
                    now_s=time.time() if now_s is None else now_s)


def run(devices: list[Device], ctx: Context) -> None:
    for dev in devices:
        ctx.publisher.subscribe(dev.source["topic"], lambda topic, data, dev=dev: handle(dev, ctx, data))
        log.info("%s: subskrypcja %s", dev.id, dev.source["topic"])
    ctx.stop.wait()
