# format: number | text | json | regex (nazwane grupy w pattern)
import json
import logging
import re
import shlex
import subprocess

from .. import record
from ..registry import Device
from . import Context, parse_scalar, poll_loop

log = logging.getLogger(__name__)


def parse_output(text: str, src: dict) -> dict | None:
    fmt = src["format"]
    if fmt == "json":
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else {"value": data}
    if fmt == "regex":
        m = re.search(src["pattern"], text)
        return {k: parse_scalar(v) for k, v in m.groupdict().items() if v is not None} if m else None
    value = parse_scalar(text)
    if fmt == "number" and not isinstance(value, (int, float)):
        return None
    return {"value": value}


def run(devices: list[Device], ctx: Context) -> None:
    def poll(dev: Device) -> None:
        src = dev.source
        cmd = src["command"]
        args = cmd if isinstance(cmd, list) else shlex.split(cmd)
        ts_event = record.utc_now_iso()
        try:
            res = subprocess.run(args, capture_output=True, text=True, timeout=float(src["timeout_s"]))
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("%s: polecenie %s nie powiodło się: %s", dev.id, args[0], e)
            return
        if res.returncode != 0:
            log.warning("%s: kod wyjścia %d: %s", dev.id, res.returncode, res.stderr.strip()[:200])
            return
        fields = parse_output(res.stdout, src)
        if fields is None:
            log.warning("%s: nie rozpoznano wyjścia: %r", dev.id, res.stdout[:200])
            return
        ctx.emit(ctx.state(dev), fields, ts_event, raw_text=res.stdout.strip())

    poll_loop(devices, ctx, poll)
