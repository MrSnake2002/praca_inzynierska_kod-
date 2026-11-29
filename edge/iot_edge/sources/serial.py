# polecenie: C,<id>,<kod>,<1|0>, odpowiedź: K,<id>,<kod>,<1|0>
# po otwarciu portu / resecie wysyłamy ponownie ostatni stan
import glob
import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone

from .. import record
from ..registry import Device
from . import Context, parse_scalar

log = logging.getLogger(__name__)


class ClockSync:
    # offset = min(odbiór - millis) z ostatnich próbek, spadek millis = reset

    def __init__(self, window: int = 60):
        self._offsets: deque[float] = deque(maxlen=window)
        self._last_millis: int | None = None

    def to_wall(self, millis: int, received_s: float) -> tuple[float, bool]:
        # (czas epoki, reset?)
        reset = self._last_millis is not None and millis < self._last_millis
        if reset:
            self._offsets.clear()
        self._last_millis = millis
        self._offsets.append(received_s - millis / 1000)
        return min(self._offsets) + millis / 1000, reset


def iso(ts_s: float) -> str:
    return datetime.fromtimestamp(ts_s, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_line(text: str, src: dict) -> dict | None:
    # None dla uciętej linii
    text = text.strip()
    if not text:
        return None
    if src["format"] == "json":
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    parts = text.split(",")
    if len(parts) != len(src["columns"]):
        return None
    return {name: parse_scalar(p) for name, p in zip(src["columns"], parts)}


def matches(dev: Device, fields: dict) -> bool:
    return all(str(fields.get(k)) == str(v) for k, v in (dev.source["match"] or {}).items())


class PortReader:

    def __init__(self, port: str, devices: list[Device], ctx: Context):
        self.port = port
        self.devices = devices
        self.ctx = ctx
        self.src = devices[0].source
        self.sync = ClockSync()
        self.last_seq: dict = {}
        self.location = devices[0].location
        self.actuators: dict[str, str] = dict(self.src.get("actuators") or {})   # nazwa -> kod
        self.by_code = {code: name for name, code in self.actuators.items()}
        self.desired: dict[str, tuple[int, bool]] = {}    # kod -> (id polecenia, włączony)
        self.ser = None
        self.write_lock = threading.Lock()
        for name in self.actuators:
            ctx.publisher.subscribe(record.command_topic(self.location, name),
                                    lambda topic, data, name=name: self.on_command(name, data))

    def ack(self, name: str, cmd_id, state: bool | None, ok: bool, error: str | None = None) -> None:
        self.ctx.publisher.publish(record.ack_topic(self.location, name), {
            "id": cmd_id, "actuator": name, "state": None if state is None else ("on" if state else "off"),
            "ok": ok, "error": error, "ts": record.utc_now_iso()})

    def on_command(self, name: str, data: bytes) -> None:
        try:
            cmd = json.loads(data)
            cmd_id, action = int(cmd["id"]), cmd["action"]
            if action not in ("on", "off"):
                raise ValueError(action)
        except (ValueError, KeyError, TypeError):
            log.warning("%s: niepoprawne polecenie dla %s: %r", self.port, name, data)
            return
        code = self.actuators[name]
        self.desired[code] = (cmd_id, action == "on")
        log.info("%s: polecenie %d: %s -> %s", self.port, cmd_id, name, action)
        if not self.send(code):
            self.ack(name, cmd_id, None, False, "port szeregowy niedostępny, wykonam po połączeniu")

    def send(self, code: str) -> bool:
        cmd_id, on = self.desired[code]
        line = f"C,{cmd_id},{code},{1 if on else 0}\n".encode()
        with self.write_lock:
            if self.ser is None:
                return False
            try:
                self.ser.write(line)
                return True
            except Exception as e:  # port zamknięty w trakcie zapisu
                log.warning("%s: nie wysłano polecenia: %s", self.port, e)
                return False

    def resend_all(self) -> None:
        for code in list(self.desired):
            self.send(code)

    def handle_ack(self, text: str) -> bool:
        # K,<id>,<kod>,<stan>; False, gdy to nie potwierdzenie
        parts = text.strip().split(",")
        if len(parts) != 4 or parts[0] != "K" or parts[2] not in self.by_code:
            return False
        try:
            cmd_id, state = int(parts[1]), parts[3] == "1"
        except ValueError:
            return False
        self.ack(self.by_code[parts[2]], cmd_id, state, True)
        return True

    def handle(self, text: str, received_s: float) -> list[dict]:
        src = self.src
        if self.actuators and text.startswith("K,") and self.handle_ack(text):
            return []
        fields = parse_line(text, src)
        if fields is None:
            log.warning("%s: pominięto uszkodzoną linię: %r", self.port, text)
            return []
        ts_s = received_s
        millis = fields.get(src["millis_field"]) if src["millis_field"] else None
        if isinstance(millis, int):
            ts_s, reset = self.sync.to_wall(millis, received_s)
            if reset:
                log.info("%s: urządzenie zostało zresetowane (millis od zera)", self.port)
                self.last_seq.clear()
                self.resend_all()
        if src["seq_field"] and isinstance(fields.get(src["seq_field"]), int):
            key = tuple(sorted((k, str(fields.get(k))) for k in (src["match"] or {})))
            seq, last = fields[src["seq_field"]], self.last_seq.get(key)
            if last is not None and seq != last + 1:
                log.warning("%s: zgubione linie: %d -> %d", self.port, last, seq)
            self.last_seq[key] = seq
        out = []
        matched = False
        for dev in self.devices:
            if matches(dev, fields):
                matched = True
                out += self.ctx.emit(self.ctx.state(dev), fields, iso(ts_s), raw_text=text.strip(),
                                     now_s=received_s)
        if not matched:
            log.debug("%s: linia bez urządzenia w rejestrze: %r", self.port, text)
        return out

    def run(self) -> None:
        import serial  # pyserial

        stop = self.ctx.stop
        while not stop.is_set():
            ports = sorted(glob.glob(self.port))
            if not ports:
                log.warning("Nie znaleziono portu %s (ponowna próba za 5 s)", self.port)
                stop.wait(5)
                continue
            try:
                with serial.Serial(ports[0], int(self.src["baud"]), timeout=1) as ser:
                    log.info("Otwarto %s (%s)", ports[0], ", ".join(d.id for d in self.devices))
                    # otwarcie portu resetuje Arduino, czyścimy bufor
                    ser.reset_input_buffer()
                    with self.write_lock:
                        self.ser = ser
                    if self.desired:
                        stop.wait(2)   # Arduino po resecie (bootloader) potrzebuje chwili
                        self.resend_all()
                    while not stop.is_set():
                        data = ser.readline()
                        if data:
                            self.handle(data.decode("utf-8", errors="replace"), time.time())
            except serial.SerialException as e:
                log.warning("Błąd portu %s: %s (ponowna próba za 5 s)", ports[0], e)
                stop.wait(5)
            finally:
                with self.write_lock:
                    self.ser = None


def run(devices: list[Device], ctx: Context) -> None:
    by_port: dict[str, list[Device]] = {}
    for dev in devices:
        by_port.setdefault(dev.source["port"], []).append(dev)
    threads = [threading.Thread(target=PortReader(p, devs, ctx).run, name=f"serial:{p}", daemon=True)
               for p, devs in by_port.items()]
    for t in threads:
        t.start()
    ctx.stop.wait()
    for t in threads:
        t.join(timeout=3)
