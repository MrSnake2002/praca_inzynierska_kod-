# pending -> publikacja co 1 s (QoS 1, retain) -> sent -> acked/failed
# po COMMAND_TTL (10 min) expired
import json
import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)

CMD_PREFIX = "iot/cmd/v1"
ACK_TOPIC = "iot/ack/v1/#"

# ten sam schemat w analytics i api
SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    id        bigserial   PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    location  text        NOT NULL,
    actuator  text        NOT NULL,
    action    text        NOT NULL,
    source    text        NOT NULL,
    rule      text,
    mode      text,
    reason    text,
    status    text        NOT NULL DEFAULT 'pending',
    sent_ts   timestamptz,
    ack_ts    timestamptz,
    ack_state text,
    error     text
);
CREATE INDEX IF NOT EXISTS commands_actuator ON commands (location, actuator, ts DESC);
CREATE TABLE IF NOT EXISTS control_rules (
    rule    text    PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT true,
    mode    text
);
"""
COMMAND_TTL_MIN = 10
EXPIRE = f"""
UPDATE commands SET status = 'expired', error = 'nie wysłano w ciągu {COMMAND_TTL_MIN} min'
WHERE status = 'pending' AND ts < now() - interval '{COMMAND_TTL_MIN} minutes'
"""
PENDING = "SELECT id, location, actuator, action FROM commands WHERE status = 'pending' ORDER BY id"
MARK_SENT = "UPDATE commands SET status = 'sent', sent_ts = now() WHERE id = %(id)s AND status = 'pending'"
ACK = """
UPDATE commands SET status = CASE WHEN %(ok)s THEN 'acked' ELSE 'failed' END,
    ack_ts = %(ts)s, ack_state = %(state)s, error = %(error)s
WHERE id = %(id)s AND status NOT IN ('shadow', 'expired')
RETURNING location, actuator
"""
STATE_ROW = """
INSERT INTO measurements (ts, ts_ingest, location, device_id, sensor_type, quantity, kind, value_bool,
    seq, quality_status, adapter, protocol, raw)
VALUES (%(ts)s, now(), %(location)s, %(actuator)s, 'actuator', 'actuator_on', 'state', %(on)s,
    %(id)s, 'good', 'control', 'mqtt', %(raw)s)
ON CONFLICT DO NOTHING
"""


def command_topic(location: str, actuator: str) -> str:
    return f"{CMD_PREFIX}/{location}/{actuator}"


def command_payload(cmd: dict) -> str:
    return json.dumps({"id": cmd["id"], "action": cmd["action"]})


def parse_ack(topic: str, payload: bytes) -> dict | None:
    # -> parametry zapytania ACK
    parts = topic.split("/")
    if len(parts) != 5:
        return None
    try:
        data = json.loads(payload)
        cmd_id = int(data["id"])
    except (ValueError, KeyError, TypeError):
        return None
    ts = data.get("ts")
    try:
        ts = datetime.fromisoformat(ts.replace("Z", "+00:00")) if isinstance(ts, str) else None
    except ValueError:
        ts = None
    return {"id": cmd_id, "ok": bool(data.get("ok", True)), "state": data.get("state"),
            "error": data.get("error"), "ts": ts or datetime.now(timezone.utc), "raw": payload.decode("utf-8", "replace")}


def dispatch(conn, publish) -> int:
    # publish() zwraca True po przekazaniu do klienta
    expired = conn.execute(EXPIRE).rowcount
    if expired:
        log.warning("Przeterminowane polecenia (ponad %d min bez wysłania): %d", COMMAND_TTL_MIN, expired)
    sent = 0
    for cmd_id, location, actuator, action in conn.execute(PENDING).fetchall():
        cmd = {"id": cmd_id, "action": action}
        if not publish(command_topic(location, actuator), command_payload(cmd)):
            break
        conn.execute(MARK_SENT, {"id": cmd_id})
        log.info("Polecenie %d: %s/%s -> %s", cmd_id, location, actuator, action)
        sent += 1
    return sent


def store_ack(conn, ack: dict) -> bool:
    row = conn.execute(ACK, ack).fetchone()
    if row is None:
        return False
    if ack["ok"] and ack["state"] in ("on", "off"):
        conn.execute(STATE_ROW, {"ts": ack["ts"], "location": row[0], "actuator": row[1],
                                 "on": ack["state"] == "on", "id": ack["id"], "raw": ack["raw"]})
    return True
