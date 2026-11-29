# python -m iot_edge.run file|gpio|serial|mqtt|command|all [--dry-run]
import argparse
import importlib
import json
import sys
import threading

from . import config, record, runtime
from .registry import SOURCES, RegistryError, load


class DryRunPublisher:
    # dry-run: wypisuje zamiast wysyłać

    def __init__(self, cfg=None):
        self.cfg = cfg
        self._lock = threading.Lock()

    def publish(self, topic: str, rec: dict) -> None:
        with self._lock:
            if "value" not in rec:   # np. potwierdzenie polecenia
                print(f"{topic}  {json.dumps(rec, ensure_ascii=False)}", flush=True)
                return
            print(f"{topic}  {rec['value']!r} {rec['unit'] or ''}  [{rec['quality']['status']}"
                  f"{' ' + ','.join(rec['quality']['flags']) if rec['quality']['flags'] else ''}]  "
                  f"raw={rec['source']['raw']!r}", flush=True)

    def publish_meta(self, topic: str, meta: dict) -> None:
        with self._lock:
            print(f"{topic}  {json.dumps(meta, ensure_ascii=False)}", flush=True)

    def subscribe(self, topic, callback) -> None:
        # mqtt potrzebuje brokera nawet w dry-run
        if not hasattr(self, "_client"):
            from .publisher import Publisher
            self._client = Publisher(self.cfg, client_id="edge-dry-run",
                                     status_topic="iot/meta/v1/dry-run/status")
        self._client.subscribe(topic, callback)

    def close(self) -> None:
        if hasattr(self, "_client"):
            self._client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m iot_edge.run", description=__doc__.split("\n\n")[0])
    parser.add_argument("source", choices=[*SOURCES, "all"], help="typ źródła albo all")
    parser.add_argument("--plik", help="plik rejestru (domyślnie config/devices.yaml albo $DEVICES_FILE)")
    parser.add_argument("--dry-run", action="store_true", help="wypisz rekordy zamiast wysyłać do MQTT")
    args = parser.parse_args(argv)

    adapter = "edge-adapter" if args.source == "all" else f"{args.source}-adapter"
    log, stop = runtime.setup(adapter)
    cfg = config.from_env()
    try:
        reg = load(args.plik, cfg.location)
    except RegistryError as e:
        log.error("Błędy w rejestrze urządzeń:\n  - %s", "\n  - ".join(e.errors))
        return 1

    types = list(SOURCES) if args.source == "all" else [args.source]
    work = {t: reg.by_source(t) for t in types if reg.by_source(t)}
    if not work:
        log.warning("Brak urządzeń ze źródłem %s w rejestrze", args.source)

    if args.dry_run:
        pub = DryRunPublisher(cfg)
    else:
        from .publisher import Publisher
        pub = Publisher(cfg, client_id=adapter, status_topic=record.status_topic(cfg.location, adapter))

    from .sources import Context
    ctx = Context(pub, adapter, stop)
    failed = threading.Event()

    def guarded(run, devices):
        try:
            run(devices, ctx)
        except Exception:
            # systemd zrestartuje (Restart=always)
            log.exception("Źródło przerwane błędem")
            failed.set()
            stop.set()

    threads = []
    for t, devices in work.items():
        module = importlib.import_module(f".sources.{t}", __package__)
        log.info("Źródło %s: %s", t, ", ".join(d.id for d in devices))
        th = threading.Thread(target=guarded, args=(module.run, devices), name=t, daemon=True)
        th.start()
        threads.append(th)
    try:
        stop.wait()
    finally:
        for th in threads:
            th.join(timeout=5)
        pub.close()
    return 1 if failed.is_set() else 0


if __name__ == "__main__":
    sys.exit(main())
