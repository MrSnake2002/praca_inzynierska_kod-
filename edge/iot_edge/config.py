import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    mqtt_password: str
    location: str


def from_env() -> Config:
    return Config(
        mqtt_host=os.environ.get("MQTT_HOST", "localhost"),
        mqtt_port=int(os.environ.get("MQTT_PORT", "1883")),
        mqtt_user=os.environ.get("MQTT_USER", "edge"),
        mqtt_password=os.environ.get("MQTT_PASSWORD", ""),
        location=os.environ.get("LOCATION", "pokoj"),
    )
