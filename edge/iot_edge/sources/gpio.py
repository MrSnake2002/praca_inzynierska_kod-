# state: każda zmiana + kontrola pinu co 1 s + heartbeat_s
# event: tylko przejście w 'trigger'
import logging
import threading
import time

from .. import record
from ..registry import Device
from . import Context

log = logging.getLogger(__name__)


def fields_for(active: bool) -> tuple[dict, str]:
    return {"active": active}, "1" if active else "0"


CHECK_S = 1.0


class StateWatch:
    # rozbieżność musi przetrwać 2 sprawdzenia (drgania styków)

    def __init__(self, heartbeat_s: float):
        self.heartbeat_s = heartbeat_s
        self.published: bool | None = None
        self.at = 0.0
        self.suspect = False
        self.lock = threading.Lock()

    def mark(self, active: bool, now: float) -> None:
        with self.lock:
            self.published, self.at, self.suspect = active, now, False

    def check(self, active: bool, now: float) -> str | None:
        # 'missed', 'heartbeat' albo None
        with self.lock:
            if active != self.published:
                if self.suspect:
                    return "missed"
                self.suspect = True
                return None
            self.suspect = False
            return "heartbeat" if now - self.at >= self.heartbeat_s else None


def run(devices: list[Device], ctx: Context) -> None:
    # import tutaj: testy bez biblioteki GPIO
    from gpiozero import Button

    buttons = []
    watched: list[tuple[Device, object, StateWatch]] = []

    def publish(dev: Device, active: bool, watch: StateWatch | None = None, level=logging.INFO) -> None:
        ts = record.utc_now_iso()  # znacznik czasu od razu w wywołaniu zwrotnym
        fields, raw = fields_for(active)
        if watch:
            watch.mark(active, time.monotonic())
        for rec in ctx.emit(ctx.state(dev), fields, ts, raw_text=raw):
            log.log(level, "%s/%s = %s", rec["device_id"], rec["quantity"], rec["value"])

    def make_handler(dev: Device, active: bool, watch: StateWatch | None = None):
        def handler() -> None:
            publish(dev, active, watch)
        return handler

    try:
        for dev in devices:
            src = dev.source
            b = Button(src["pin"], pull_up=bool(src["pull_up"]), bounce_time=float(src["bounce_s"]) or None)
            buttons.append(b)
            if src["mode"] == "state":
                watch = StateWatch(dev.heartbeat_s)
                watched.append((dev, b, watch))
                b.when_pressed = make_handler(dev, True, watch)
                b.when_released = make_handler(dev, False, watch)
                publish(dev, b.is_pressed, watch)  # stan początkowy po starcie
            elif src["trigger"] == "active":
                b.when_pressed = make_handler(dev, True)
            else:
                b.when_released = make_handler(dev, False)
            log.info("%s: GPIO%d (%s)", dev.id, src["pin"], src["mode"])
        while not ctx.stop.wait(CHECK_S if watched else None):
            for dev, b, watch in watched:
                active = b.is_pressed
                what = watch.check(active, time.monotonic())
                if what == "missed":
                    log.warning("%s: zgubiona zmiana stanu wejścia, publikuję stan z pinu", dev.id)
                    publish(dev, active, watch, logging.WARNING)
                elif what == "heartbeat":
                    publish(dev, active, watch, logging.DEBUG)
    finally:
        for b in buttons:
            b.close()
