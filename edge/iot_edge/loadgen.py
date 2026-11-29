# test T4: python -m iot_edge.loadgen --rate 100 --duration 300
# sprzątanie: DELETE FROM measurements WHERE location = 'test-obciazenie';
import argparse
import itertools
import json
import time

from . import config, record
from .publisher import Publisher


def make_record(location: str, device: str, seq: int) -> dict:
    ts = record.utc_now_iso()
    return record.measurement(device_id=device, sensor_type="symulator", location=location, quantity="load_test",
                              value=1, unit=None, ts_event=ts, seq=seq, adapter="symulator",
                              protocol="loadgen", raw=str(seq), kind="event")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m iot_edge.loadgen", description=__doc__.split("\n\n")[0])
    ap.add_argument("--rate", type=float, required=True, help="wiadomości na sekundę (np. 10, 100, 1000)")
    ap.add_argument("--duration", type=float, default=300, help="czas trwania [s]")
    ap.add_argument("--devices", type=int, default=10, help="liczba symulowanych urządzeń")
    ap.add_argument("--location", default="test-obciazenie")
    a = ap.parse_args(argv)
    cfg = config.from_env()
    loc = a.location
    pub = Publisher(cfg, client_id=f"loadgen-{int(time.time())}", status_topic=record.status_topic(loc, "symulator"))
    time.sleep(1.0)   # połączenie z brokerem
    devices = [f"symulator-{i:03d}" for i in range(a.devices)]
    seqs = dict.fromkeys(devices, 0)
    start = time.monotonic()
    sent = 0
    for n in itertools.count():
        due = start + n / a.rate
        now = time.monotonic()
        if now - start >= a.duration:
            break
        if due > now:
            time.sleep(due - now)
        dev = devices[n % len(devices)]
        info = pub.client.publish(record.data_topic(loc, dev, "load_test"),
                                  json.dumps(make_record(loc, dev, seqs[dev])), qos=1)
        seqs[dev] += 1
        sent += 1
    elapsed = time.monotonic() - start
    # QoS 1: czekaj na potwierdzenie ostatniej wiadomości
    if sent:
        info.wait_for_publish(timeout=120)
    acked = time.monotonic() - start
    pub.close()
    print(f"Wysłano {sent} wiadomości w {elapsed:.1f} s: {sent / elapsed:.1f}/s (zadane {a.rate:g}/s); "
          f"ostatnie potwierdzenie brokera po {acked:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
