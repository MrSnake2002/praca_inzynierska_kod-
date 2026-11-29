# udaje urządzenia: iot/cmd/v1/# -> opóźnienie -> iot/ack/v1/...
import json
import logging
import os
import random
import signal
import threading
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

log = logging.getLogger("actuator-sim")

CMD_TOPIC = "iot/cmd/v1/#"
DELAY_S = (0.05, 0.4)   # symulowany czas reakcji urządzenia


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def respond(topic: str, payload: bytes) -> tuple[str, dict] | None:
    # None dla złego polecenia
    parts = topic.split("/")
    if len(parts) != 5 or parts[:3] != ["iot", "cmd", "v1"]:
        return None
    location, actuator = parts[3], parts[4]
    try:
        cmd = json.loads(payload)
        cmd_id, action = int(cmd["id"]), cmd["action"]
    except (ValueError, KeyError, TypeError):
        return None
    ok = action in ("on", "off")
    return f"iot/ack/v1/{location}/{actuator}", {
        "id": cmd_id, "actuator": actuator, "state": action if ok else None, "ok": ok,
        "error": None if ok else f"nieznana akcja {action!r}", "ts": now_iso(), "simulated": True}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=os.environ.get("MQTT_CLIENT_ID", "actuator-sim"),
                         protocol=mqtt.MQTTv5)
    client.username_pw_set(os.environ.get("MQTT_USER", "laptop"), os.environ.get("MQTT_PASSWORD", ""))

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("Broker odrzucił połączenie: %s", reason_code)
            return
        log.info("Połączono z brokerem, czekam na polecenia (%s)", CMD_TOPIC)
        c.subscribe(CMD_TOPIC, qos=1)

    def on_message(c, userdata, msg):
        out = respond(msg.topic, msg.payload)
        if out is None:
            log.warning("Niepoprawne polecenie %s: %r", msg.topic, msg.payload)
            return
        topic, ack = out
        log.info("Odebrano %s: %s -> %s", msg.topic, msg.payload.decode(errors="replace"), ack["state"])
        threading.Timer(random.uniform(*DELAY_S), lambda: c.publish(topic, json.dumps(ack), qos=1)).start()

    client.on_connect = on_connect
    client.on_message = on_message
    host, port = os.environ.get("MQTT_HOST", "192.168.0.181"), int(os.environ.get("MQTT_PORT", "1883"))
    client.connect_async(host, port, keepalive=30)
    client.loop_start()
    try:
        stop.wait()
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
