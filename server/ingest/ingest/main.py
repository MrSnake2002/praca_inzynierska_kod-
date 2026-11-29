# trwała sesja: broker na RPi trzyma QoS 1, gdy laptop off
# PUBACK dopiero po zapisie w bazie
import logging
import os
import signal
import threading

import paho.mqtt.client as mqtt
import psycopg
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from . import control
from .store import Store
from .validate import SCHEMA_PATH, Rejected, Validator, to_row

log = logging.getLogger("ingest")

TOPIC = "iot/v1/#"
SESSION_EXPIRY_S = 14 * 24 * 3600  # jak persistent_client_expiration w Mosquitto


def handle(topic: str, payload: bytes, validator: Validator, store: Store) -> str:
    # 'status', 'stored', 'duplicate' albo 'rejected'
    parts = topic.split("/")
    if len(parts) == 5 and parts[4] == "status":
        store.insert_status(parts[2], parts[3], payload.decode("utf-8", errors="replace"))
        return "status"
    try:
        rec = validator.parse(topic, payload)
    except Rejected as e:
        log.warning("Odrzucono %s: %s", topic, e)
        store.insert_rejected(topic, payload, str(e))
        return "rejected"
    return "stored" if store.insert_measurement(to_row(rec)) else "duplicate"


class ControlLink:
    # osobne połączenie z bazą

    def __init__(self, dsn: str):
        self.dsn = dsn
        self.conn: psycopg.Connection | None = None
        self.lock = threading.Lock()

    def _connect(self) -> psycopg.Connection:
        if self.conn is None or self.conn.closed:
            self.conn = psycopg.connect(self.dsn, autocommit=True)
            self.conn.execute(control.SCHEMA)
        return self.conn

    def run(self, client: mqtt.Client, stop: threading.Event) -> None:
        def publish(topic: str, payload: str) -> bool:
            if not client.is_connected():
                return False
            return client.publish(topic, payload, qos=1, retain=True).rc == mqtt.MQTT_ERR_SUCCESS

        while not stop.wait(1.0):
            try:
                with self.lock:
                    control.dispatch(self._connect(), publish)
            except psycopg.Error as e:
                log.warning("Sterowanie: błąd bazy (%s), ponawiam", e)
                self.conn = None

    def ack(self, topic: str, payload: bytes) -> None:
        ack = control.parse_ack(topic, payload)
        if ack is None:
            log.warning("Niepoprawne potwierdzenie %s: %r", topic, payload)
            return
        try:
            with self.lock:
                if not control.store_ack(self._connect(), ack):
                    log.warning("Potwierdzenie nieznanego polecenia %s", ack["id"])
        except psycopg.Error as e:
            log.warning("Sterowanie: nie zapisano potwierdzenia %s (%s)", ack["id"], e)
            self.conn = None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    validator = Validator(SCHEMA_PATH)
    store = Store(os.environ["DATABASE_URL"])
    link = ControlLink(os.environ["DATABASE_URL"])
    counts: dict[str, int] = {}

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=os.environ.get("MQTT_CLIENT_ID", "server-ingest"),
                         protocol=mqtt.MQTTv5, manual_ack=True)
    client.username_pw_set(os.environ.get("MQTT_USER", "laptop"), os.environ.get("MQTT_PASSWORD", ""))

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("Broker odrzucił połączenie: %s", reason_code)
            return
        log.info("Połączono z brokerem (sesja %s)", "wznowiona" if flags.session_present else "nowa")
        c.subscribe(TOPIC, qos=1)
        c.subscribe(control.ACK_TOPIC, qos=1)

    def on_message(c, userdata, msg):
        if msg.topic.startswith("iot/ack/"):
            link.ack(msg.topic, msg.payload)
            c.ack(msg.mid, msg.qos)
            return
        result = handle(msg.topic, msg.payload, validator, store)
        c.ack(msg.mid, msg.qos)
        counts[result] = counts.get(result, 0) + 1
        if sum(counts.values()) % 500 == 0:
            log.info("Odebrano: %s", counts)

    def on_connect_fail(c, userdata):
        log.warning("Nie można połączyć się z brokerem %s:%s, ponawiam", host, port)

    def on_disconnect(c, userdata, flags, reason_code, properties):
        if not stop.is_set():
            log.warning("Rozłączono z brokerem: %s, ponawiam", reason_code)

    client.on_connect = on_connect
    client.on_connect_fail = on_connect_fail
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    props = Properties(PacketTypes.CONNECT)
    props.SessionExpiryInterval = SESSION_EXPIRY_S
    host, port = os.environ.get("MQTT_HOST", "192.168.0.181"), int(os.environ.get("MQTT_PORT", "1883"))
    log.info("Łączenie z brokerem %s:%s jako %s", host, port, os.environ.get("MQTT_USER", "laptop"))
    client.connect_async(host, port, keepalive=30, clean_start=False, properties=props)
    client.loop_start()
    threading.Thread(target=link.run, args=(client, stop), name="sterowanie", daemon=True).start()
    try:
        stop.wait()
    finally:
        stop.set()
        client.disconnect()
        client.loop_stop()
        log.info("Zakończono, odebrano: %s", counts)


if __name__ == "__main__":
    main()
