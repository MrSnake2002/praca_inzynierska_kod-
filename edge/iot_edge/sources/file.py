# dir może być globem; {dir} w id = osobne urządzenie na katalog, 'where' wybiera katalog
import glob
import logging
import time
from pathlib import Path

from .. import record
from ..registry import Device
from . import Context, parse_scalar, poll_loop

log = logging.getLogger(__name__)


def read_text(path: Path) -> str:
    return path.read_text().strip("\0\r\n\t ")


def find_dirs(dev: Device) -> list[Path]:
    dirs = [Path(p) for p in sorted(glob.glob(dev.source["dir"])) if Path(p).is_dir()]
    where = dev.source["where"] or {}
    if where:
        def matches(d: Path) -> bool:
            try:
                return all(read_text(d / f) == str(v) for f, v in where.items())
            except OSError:
                return False
        dirs = [d for d in dirs if matches(d)]
    return dirs


def read_fields(d: Path, files: dict) -> tuple[dict, dict]:
    # OSError, gdy brak pliku albo czujnik milczy
    raw = {name: read_text(d / fname) for name, fname in files.items()}
    return {k: parse_scalar(v) for k, v in raw.items()}, raw


def read_with_retry(d: Path, src: dict) -> tuple[dict, dict]:
    attempts = max(1, int(src["retries"]))
    for attempt in range(attempts):
        try:
            return read_fields(d, src["files"])
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(float(src["retry_delay_s"]))
    raise AssertionError("nieosiągalne")


def instances(dev: Device) -> list[tuple[str, Path]]:
    dirs = find_dirs(dev)
    if dev.is_template:
        return [(dev.id.replace("{dir}", d.name.lower()), d) for d in dirs]
    return [(dev.id, dirs[0])] if dirs else []


def run(devices: list[Device], ctx: Context) -> None:
    missing: set[str] = set()

    def poll(dev: Device) -> None:
        found = instances(dev)
        if not found:
            if dev.id not in missing:
                log.warning("%s: brak %s%s", dev.id, dev.source["dir"],
                            f" z {dev.source['where']}" if dev.source["where"] else "")
                missing.add(dev.id)
            return
        missing.discard(dev.id)
        for device_id, d in found:
            ts_event = record.utc_now_iso()  # pomiar w sysfs zaczyna się w chwili odczytu pliku
            try:
                fields, raw = read_with_retry(d, dev.source)
            except OSError as e:
                log.warning("Nieudany odczyt %s (%s): %s", device_id, d, e)
                continue
            ctx.emit(ctx.state(dev, device_id), fields, ts_event, fields_raw=raw)

    poll_loop(devices, ctx, poll)
