# docker compose run --rm report --days 14
import argparse
import csv
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from . import queries as q  # noqa: E402
from .metrics import find_outages, seq_stats  # noqa: E402

log = logging.getLogger("report")
METHOD_LABELS = {"naive": "naiwna", "linear": "trend liniowy", "holt": "Holt"}
METHOD_COLORS = {"naive": "#8a8f98", "linear": "#e8830c", "holt": "#1aa260"}


def fmt(v, digits: int = 3) -> str:
    if v is None:
        return ""
    if isinstance(v, Decimal):  # extract(epoch ...) zwraca numeric
        v = float(v)
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return str(v)


class Report:
    def __init__(self, out: Path):
        self.out = out
        self.md: list[str] = []
        out.mkdir(parents=True, exist_ok=True)

    def table(self, name: str, title: str, columns: list[str], rows: list[list], note: str = "") -> None:
        # CSV pełna precyzja, podsumowanie zaokrąglone
        with open(self.out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(columns)
            w.writerows([[fmt(v, 6) for v in r] for r in rows])
        self.md += [f"## {title}", ""]
        if note:
            self.md += [note, ""]
        if not rows:
            self.md += ["(brak danych w tym okresie)", ""]
            return
        self.md += ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
        self.md += ["| " + " | ".join(fmt(v) for v in r) + " |" for r in rows]
        self.md += ["", f"Plik: `{name}.csv`", ""]

    def image(self, name: str, title: str) -> None:
        self.md += [f"![{title}]({name}.png)", ""]

    def save(self, header: list[str]) -> Path:
        path = self.out / "podsumowanie.md"
        path.write_text("\n".join(header + [""] + self.md), encoding="utf-8")
        return path


def latency(conn, p: dict, r: Report) -> None:
    rows = []
    for x in conn.execute(q.LATENCY, p).fetchall():
        e, t, tot = (x[k] or [None] * 3 for k in ("edge", "transport", "total"))
        rows.append([x["adapter"], x["n"], x["delayed"], e[0], e[1], t[0], t[1], tot[0], tot[1], tot[2],
                     x["total_min"], x["total_max"]])
    r.table("opoznienia", "Opóźnienie od pomiaru do zapisu w bazie [s]",
            ["adapter", "rekordy", "dosłane po przerwie", "RPi p50", "RPi p95", "przesył p50", "przesył p95",
             "razem p50", "razem p95", "razem p99", "razem min", "razem max"], rows,
            f"RPi = ts_ingest − ts (odczyt i utworzenie rekordu), przesył = ts_db − ts_ingest (MQTT, walidacja, "
            f"zapis). Percentyle tylko z rekordów zapisanych w ciągu {q.LIVE_LIMIT_S} s; pozostałe to dane "
            f"dosłane z kolejki brokera po przerwie. Ujemne wartości oznaczają różnicę zegarów RPi i laptopa.")

    samples = defaultdict(list)
    for x in conn.execute(q.LATENCY_SAMPLES, p).fetchall():
        samples[x["adapter"]].append(max(float(x["total"]), 1e-3))
    if samples:
        fig, ax = plt.subplots(figsize=(7, 4))
        for adapter, vals in sorted(samples.items()):
            vals.sort()
            ax.step(vals, [(i + 1) / len(vals) for i in range(len(vals))], where="post", label=adapter)
        ax.set_xscale("log")
        ax.set_xlabel("opóźnienie pomiar → baza [s]")
        ax.set_ylabel("dystrybuanta empiryczna")
        ax.grid(alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(r.out / "opoznienia.png", dpi=150)
        plt.close(fig)
        r.image("opoznienia", "Dystrybuanta opóźnienia")


def completeness(conn, p: dict, r: Report) -> None:
    by_device = defaultdict(list)
    adapters = {}
    for x in conn.execute(q.MESSAGES, p).fetchall():
        by_device[x["device_id"]].append(x["seq"])
        adapters[x["device_id"]] = x["adapter"]
    rows = []
    for device, seqs in sorted(by_device.items()):
        s = seq_stats(seqs)
        rows.append([adapters[device], device, s.received, s.lost, s.delivery, s.restarts])
    r.table("dostarczenie", "Dostarczenie wiadomości (numery seq)",
            ["adapter", "urządzenie", "odebrane", "zgubione", "skuteczność", "restarty adaptera"], rows,
            "Zgubione = brakujące numery seq między kolejnymi wiadomościami urządzenia. Nieudany odczyt "
            "czujnika nie zwiększa seq, więc liczy się tylko utrata w transmisji. Po restarcie adaptera seq "
            "zaczyna od zera; utrata w chwili restartu nie jest liczona.")

    rows = [[x["device_id"], x["quantity"], x["n"], x["median_gap"], x["max_gap"] / 60, x["gaps"], x["gap_s"] / 3600]
            for x in conn.execute(q.GAPS, p).fetchall()]
    r.table("ciaglosc", "Ciągłość szeregów pomiarowych",
            ["urządzenie", "wielkość", "pomiary", "typowy odstęp [s]", "najdłuższa przerwa [min]",
             "luki", "łączny czas luk [h]"], rows,
            "Luka = odstęp między pomiarami dłuższy niż max(15 min, 5 × typowy odstęp).")


def outages(conn, p: dict, r: Report) -> None:
    arrivals = [x["ts_db"] for x in conn.execute(q.ARRIVALS, p).fetchall()]
    rows = []
    for o in find_outages(arrivals):
        gp = {"gap_start": o.start, "gap_end": o.end}
        rec = conn.execute(q.RECOVERED, gp).fetchone()
        rate = conn.execute(q.RATE_BEFORE, gp).fetchone()["per_min"]
        hole = conn.execute(q.TS_HOLE, gp).fetchone()
        expected = float(rate) * o.minutes
        rows.append([o.start, o.end, o.minutes, rec["recovered"], expected,
                     rec["recovered"] / expected if expected else None,
                     hole["hole_s"] / 60 if hole else None])
    r.table("przerwy", "Przerwy w zapisie do bazy i dane odzyskane z kolejki brokera",
            ["początek", "koniec", "minuty", "odzyskane rekordy", "oczekiwane rekordy", "odzyskano",
             "najdłuższa dziura w danych [min]"], rows,
            "Przerwa = brak jakiegokolwiek zapisu do bazy przez ponad 5 min. Oczekiwane rekordy = tempo z godziny "
            "przed przerwą × czas przerwy. Dziura w danych blisko 0 oznacza, że bufor odtworzył całą przerwę; "
            "dziura równa długości przerwy oznacza, że nic nie odzyskano (np. RPi też było wyłączone).")


def status_and_rejected(conn, p: dict, r: Report) -> None:
    rows = [[x["ts"], x["location"], x["adapter"], x["state"]] for x in conn.execute(q.ADAPTER_STATUS, p).fetchall()]
    with open(r.out / "status_adapterow.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ts", "lokalizacja", "adapter", "stan"])
        w.writerows([[fmt(v) for v in x] for x in rows])
    offline = defaultdict(int)
    for _, _, adapter, state in rows:
        offline[adapter] += state == "offline"
    r.table("status_podsumowanie", "Zmiany stanu adapterów (Last Will)",
            ["adapter", "przejścia w offline"], [[a, n] for a, n in sorted(offline.items())],
            "Pełna lista zmian: `status_adapterow.csv`.")

    rows = [[x["error"], x["n"], x["first"], x["last"]] for x in conn.execute(q.REJECTED, p).fetchall()]
    r.table("odrzucone", "Wiadomości odrzucone przez walidację", ["błąd", "liczba", "pierwsza", "ostatnia"], rows)


def fusion(conn, p: dict, r: Report) -> None:
    rows = [[x["device_id"], x["quantity"], x["n"], x["mean"], x["mean_uncertainty"], x["with_rejection"],
             x["inconsistent"], x["single_source"]] for x in conn.execute(q.FUSION, p).fetchall()]
    r.table("fuzja", "Fuzja: wyniki i flagi",
            ["urządzenie", "wielkość", "wyniki", "średnia", "średnia niepewność σ", "z odrzuconym czujnikiem",
             "niespójne", "jedno źródło"], rows,
            "Udziały flag jako ułamek wyników fuzji (0–1).")
    rows = [[x["fusion"], x["quantity"], x["sensor"], x["n"]] for x in conn.execute(q.FUSION_REJECTIONS, p).fetchall()]
    r.table("fuzja_odrzucenia", "Fuzja: odrzucenia według czujnika", ["fuzja", "wielkość", "czujnik", "odrzucenia"], rows)
    rows = [[x["device_id"], x["quantity"], x["n"], x["bias"], x["sd"], x["mean_abs"]]
            for x in conn.execute(q.SENSOR_VS_FUSION, p).fetchall()]
    r.table("czujnik_vs_fuzja", "Odchylenie czujników od wyniku fuzji (średnie minutowe)",
            ["czujnik", "wielkość", "minuty", "średnia różnica", "odchylenie std.", "średnia wartość bezwzględna"], rows,
            "Różnica = czujnik − fuzja. Czujnik sam wchodzi do fuzji, więc różnice są zaniżone, "
            "chyba że został odrzucony.")


def anomalies(conn, p: dict, r: Report) -> None:
    rows = [[x["device_id"], x["quantity"], x["method"], x["episodes"], x["total_s"] / 60, x["max_ratio"]]
            for x in conn.execute(q.ANOMALIES, p).fetchall()]
    r.table("anomalie", "Anomalie (epizody)",
            ["urządzenie", "wielkość", "metoda", "epizody", "łączny czas [min]", "maks. wynik / próg"], rows)


def forecast(conn, p: dict, r: Report) -> None:
    data = conn.execute(q.FORECAST, p).fetchall()
    naive = {(x["device_id"], x["quantity"], x["horizon_min"]): float(x["rmse"]) for x in data if x["method"] == "naive"}

    def skill(x) -> float | None:
        ref = naive.get((x["device_id"], x["quantity"], x["horizon_min"]))
        return 1 - float(x["rmse"]) / ref if ref else None

    rows = [[x["device_id"], x["quantity"], x["horizon_min"], METHOD_LABELS.get(x["method"], x["method"]), x["n"],
             x["mae"], x["rmse"], x["bias"], x["coverage"], skill(x)] for x in data]
    r.table("prognozy", "Trafność prognoz",
            ["urządzenie", "wielkość", "horyzont [min]", "metoda", "prognozy", "MAE", "RMSE", "obciążenie",
             "pokrycie 95%", "SS"], rows,
            "Obciążenie = średnia (prognoza − wartość rzeczywista). Pokrycie = ułamek wartości rzeczywistych "
            "w przedziale 95%. SS = 1 − RMSE / RMSE metody naiwnej dla tego samego horyzontu.")
    series = sorted({(x["device_id"], x["quantity"]) for x in data})
    if not series:
        return
    fig, axes = plt.subplots(len(series), 2, figsize=(9, 3.2 * len(series)), squeeze=False)
    for (device, quantity), (ax_mae, ax_cov) in zip(series, axes):
        for method in ("naive", "linear", "holt"):
            pts = [x for x in data if x["device_id"] == device and x["quantity"] == quantity and x["method"] == method]
            if not pts:
                continue
            hs = [x["horizon_min"] for x in pts]
            kw = dict(marker="o", color=METHOD_COLORS[method], label=METHOD_LABELS[method])
            ax_mae.plot(hs, [x["mae"] for x in pts], **kw)
            ax_cov.plot(hs, [x["coverage"] for x in pts], **kw)
        ax_mae.set_title(f"{device} · {quantity}: MAE")
        ax_cov.set_title(f"{device} · {quantity}: pokrycie przedziału 95%")
        ax_cov.axhline(0.95, color="black", lw=0.8, ls="--")
        ax_cov.set_ylim(0, 1.05)
        for ax in (ax_mae, ax_cov):
            ax.set_xlabel("horyzont [min]")
            ax.grid(alpha=0.3)
        ax_mae.legend()
    fig.tight_layout()
    fig.savefig(r.out / "prognozy.png", dpi=150)
    plt.close(fig)
    r.image("prognozy", "Trafność prognoz")


def first_seen(conn, p: dict, r: Report) -> None:
    rows = [[x["device_id"], x["adapter"], ", ".join(x["quantities"]), x["first_ts"], x["first_db"], x["n"]]
            for x in conn.execute(q.FIRST_SEEN, p).fetchall()]
    r.table("urzadzenia", "Urządzenia: pierwszy pomiar w okresie (T2)",
            ["urządzenie", "adapter", "wielkości", "pierwszy pomiar", "pierwszy zapis w bazie", "rekordy"], rows,
            "Czas dodania czujnika (T2) = pierwszy zapis w bazie − chwila restartu usługi po dopisaniu wpisu do "
            "rejestru (zapisana ręcznie).")


def clocks(conn, p: dict, r: Report) -> None:
    rows = [[x["adapter"], x["n"], x["negative"], x["transport_min"], x["transport_p1"]]
            for x in conn.execute(q.CLOCKS, p).fetchall()]
    r.table("zegary", "Zegary RPi i laptopa (T6)",
            ["adapter", "rekordy", "ujemny przesył", "przesył min [s]", "przesył p1 [s]"], rows,
            "Przesył = ts_db (zegar laptopa) − ts_ingest (zegar RPi). Wartości ujemne są niemożliwe fizycznie, "
            "więc ich liczba i minimum pokazują, o ile zegar laptopa bywa za zegarem RPi.")
    rows = [[x["segment"], x["n"], x["od"], x["do_"], x["hours"], x["ppm"]]
            for x in conn.execute(q.ARDUINO_DRIFT, p).fetchall()]
    r.table("dryf_arduino", "Dryf zegara Arduino względem RPi (T6)",
            ["okres bez resetu", "linie", "od", "do", "godziny", "dryf [ppm]"], rows,
            "Nachylenie (czas odbioru na RPi − millis()/1000) w okresie bez resetu płytki. Dodatnie: zegar "
            "płytki spóźnia się względem RPi. 100 ppm = 8,6 s na dobę.")


def control(conn, p: dict, r: Report) -> None:
    rows = [[x["rule"], x["mode"], "w cieniu" if x["shadow"] else "wykonane", x["action"], x["n"], x["first"],
             x["last"]] for x in conn.execute(q.CONTROL, p).fetchall()]
    r.table("sterowanie", "Decyzje reguł sterowania (T11 na danych rzeczywistych)",
            ["reguła", "tryb", "status", "akcja", "liczba", "pierwsza", "ostatnia"], rows)
    rows = [[x["mode"], x["switch_on"], x["on_minutes"]] for x in conn.execute(q.CONTROL_ON_TIME, p).fetchall()]
    r.table("sterowanie_tryby", "Wentylator według trybu (decyzje wykonane i w cieniu)",
            ["tryb", "włączenia", "czas włączenia [min]"], rows,
            "Oba tryby liczone na tych samych danych; jeden jest wykonywany, drugi zapisywany w cieniu.")


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Raport pomiarowy platformy IoT")
    ap.add_argument("--days", type=float, default=14, help="ostatnie N dni (domyślnie 14)")
    ap.add_argument("--start", help="początek, np. 2026-11-03T00:00+01:00 (zamiast --days)")
    ap.add_argument("--end", help="koniec (domyślnie teraz)")
    ap.add_argument("--out", default=os.environ.get("REPORT_DIR", "wyniki"), help="katalog wyników")
    return ap.parse_args(argv)


def run(conn, start: datetime, end: datetime, out: Path) -> Path:
    p = {"start": start, "end": end}
    r = Report(out)
    for section in (latency, completeness, outages, status_and_rejected, first_seen, clocks, fusion, anomalies,
                    forecast, control):
        log.info("Sekcja: %s", section.__name__)
        try:
            section(conn, p, r)
        except psycopg.errors.UndefinedTable as e:  # np. brak tabeli predictions przed pierwszym startem analytics
            log.warning("Pominięto sekcję %s: %s", section.__name__, e)
            r.md += [f"(sekcja {section.__name__} pominięta: brak tabeli w bazie)", ""]
    return r.save([
        "# Raport pomiarowy",
        "",
        f"Okres: {fmt(start)} – {fmt(end)} UTC. Wygenerowano: {fmt(datetime.now(timezone.utc))} UTC.",
        "Zestawienie wygenerowane automatycznie (`python -m evaluation.report`); pełne dane w plikach CSV.",
    ])


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    a = parse_args(argv)
    end = datetime.fromisoformat(a.end) if a.end else datetime.now(timezone.utc)
    start = datetime.fromisoformat(a.start) if a.start else end - timedelta(days=a.days)
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, autocommit=True) as conn:
        # bez planów równoległych: TimescaleDB rzuca 'subplan SubPlan 1 was not initialized'
        conn.execute("SET max_parallel_workers_per_gather = 0")
        path = run(conn, start, end, Path(a.out))
    log.info("Gotowe: %s", path)


if __name__ == "__main__":
    main()
