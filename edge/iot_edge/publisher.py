import json
import logging
from collections.abc import Callable

import paho.mqtt.client as mqtt

from .config import Config

log = logging.getLogger(__name__)


class Publisher:
    def __init__(self, cfg: Config, client_id: str, status_topic: str):
        self.status_topic = status_topic
        self._subscriptions: list[str] = []
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=client_id, protocol=mqtt.MQTTv5)
        self.client.username_pw_set(cfg.mqtt_user, cfg.mqtt_password)
        # Last Will: broker sam ogłosi offline
        self.client.will_set(status_topic, "offline", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.connect_async(cfg.mqtt_host, cfg.mqtt_port, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("Broker odrzucił połączenie: %s", reason_code)
            return
        log.info("Połączono z brokerem MQTT")
        client.publish(self.status_topic, "online", qos=1, retain=True)
        # po reconnect odnowić subskrypcje
        for topic in self._subscriptions:
            client.subscribe(topic, qos=1)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        log.warning("Rozłączono z brokerem: %s (paho połączy się ponownie)", reason_code)

    def subscribe(self, topic: str, callback: Callable[[str, bytes], None]) -> None:
        self._subscriptions.append(topic)
        self.client.message_callback_add(topic, lambda c, u, msg: callback(msg.topic, msg.payload))
        if self.client.is_connected():
            self.client.subscribe(topic, qos=1)

    def publish(self, topic: str, record: dict) -> None:
        # bez połączenia paho kolejkuje QoS 1
        self.client.publish(topic, json.dumps(record, ensure_ascii=False), qos=1)

    def publish_meta(self, topic: str, meta: dict) -> None:
        self.client.publish(topic, json.dumps(meta, ensure_ascii=False), qos=1, retain=True)

    def close(self) -> None:
        info = self.client.publish(self.status_topic, "offline", qos=1, retain=True)
        if self.client.is_connected():
            info.wait_for_publish(timeout=2)
        self.client.disconnect()
        self.client.loop_stop()
