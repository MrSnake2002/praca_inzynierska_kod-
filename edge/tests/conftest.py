import json
from pathlib import Path

import jsonschema
import pytest

from iot_edge import registry
from iot_edge.sources import Context

SCHEMA = json.loads((Path(__file__).parents[2] / "schemas" / "measurement.schema.json").read_text())


@pytest.fixture
def validate():
    return lambda rec: jsonschema.validate(rec, SCHEMA)


@pytest.fixture
def reg():
    return registry.load(registry.DEFAULT_FILE, "pokoj")


class FakePublisher:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []
        self.meta: dict[str, dict] = {}
        self.subscriptions: dict = {}

    def publish(self, topic, rec):
        self.records.append((topic, rec))

    def publish_meta(self, topic, meta):
        self.meta[topic] = meta

    def subscribe(self, topic, callback):
        self.subscriptions[topic] = callback


@pytest.fixture
def ctx():
    import threading
    return Context(FakePublisher(), "test-adapter", threading.Event())


@pytest.fixture
def entry():
    # także enabled: false
    import yaml

    def get(device_id):
        data = yaml.safe_load(registry.DEFAULT_FILE.read_text(encoding="utf-8"))
        raw = next(d for d in data["devices"] if d["id"] == device_id)
        raw = {k: v for k, v in raw.items() if k != "enabled"}
        return registry.parse({"devices": [raw]}, "pokoj").devices[0]
    return get
