import logging
import signal
import threading


def setup(name: str) -> tuple[logging.Logger, threading.Event]:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    return logging.getLogger(name), stop
