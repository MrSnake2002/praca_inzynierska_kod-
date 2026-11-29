import logging
import threading
import time
from collections.abc import Callable

from .. import record
from ..device import DeviceState
from ..registry import Device

log = logging.getLogger(__name__)


def parse_scalar(text: str):
    # "24312" -> 24312, "22.5" -> 22.5, reszta: napis bez spacji
    text = text.strip("\0\r\n\t ")
    for conv in (int, float):
        try:
            return conv(text)
        except ValueError:
            pass
    return text


class Context:
    # bezpieczne wątkowo

    def __init__(self, publisher, adapter: str, stop: threading.Event):
        self.publisher = publisher
        self.adapter = adapter
        self.stop = stop
        self._states: dict[str, DeviceState] = {}
        self._lock = threading.Lock()

    def state(self, device: Device, device_id: str | None = None) -> DeviceState:
        device_id = device_id or device.id
        with self._lock:
            st = self._states.get(device_id)
            if st is None:
                st = self._states[device_id] = DeviceState(device, device_id, self.adapter)
                self.publisher.publish_meta(record.meta_topic(device.location, device_id),
                                            device.meta(device_id))
            return st

    def emit(self, st: DeviceState, fields: dict, ts_event: str | None = None, raw_text: str = "",
             fields_raw: dict | None = None, now_s: float | None = None) -> list[dict]:
        ts_event = ts_event or record.utc_now_iso()
        now_s = time.time() if now_s is None else now_s
        with self._lock:
            recs = st.records(fields, ts_event, now_s, raw_text, fields_raw)
        for rec in recs:
            self.publisher.publish(record.data_topic(rec["location"], rec["device_id"], rec["quantity"]), rec)
        return recs


def poll_loop(devices: list[Device], ctx: Context, poll: Callable[[Device], None]) -> None:
    due = {i: 0.0 for i in range(len(devices))}
    while not ctx.stop.is_set():
        now = time.monotonic()
        for i, dev in enumerate(devices):
            if due[i] <= now:
                due[i] = now + float(dev.source["period_s"])
                try:
                    poll(dev)
                except Exception:  # jeden wadliwy czujnik nie zatrzymuje pozostałych
                    log.exception("Błąd odczytu %s", dev.id)
        if not devices:
            ctx.stop.wait(60)
            continue
        ctx.stop.wait(max(0.05, min(due.values()) - time.monotonic()))
