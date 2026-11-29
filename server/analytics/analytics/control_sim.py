# T11: model pokoju dC/dt = n*G/V*1e6 - (Q_inf + Q_fan)/V * (C - C_out)
# python -m analytics.control_sim [--runs 20] [--csv plik.csv]
import argparse
import csv
import random
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import control, ventilation

STEP = timedelta(minutes=1)
TREND_WINDOW = 15            # minut historii do prognozy, jak CO2_TREND_WINDOW w main.py


@dataclass
class Room:
    volume: float = 50.0             # m3 (pokój ok. 20 m2)
    outdoor: float = 420.0           # ppm
    emission: float = 0.0003         # m3/min CO2 na osobę przy pracy siedzącej (ok. 18 l/h)
    infiltration_ach: float = 0.5    # wymiany powietrza na godzinę przy zamkniętym oknie
    fan_flow: float = 2.0            # m3/min (120 m3/h, mały wentylator ścienny)
    noise: float = 15.0              # ppm, odchylenie standardowe szumu czujnika

    def step(self, c: float, people: int, fan: bool, minutes: float = 1.0) -> float:
        q = self.volume * self.infiltration_ach / 60 + (self.fan_flow if fan else 0.0)
        # Euler, 10 podkroków
        dt = minutes / 10
        for _ in range(10):
            c += (people * self.emission / self.volume * 1e6 - q / self.volume * (c - self.outdoor)) * dt
        return c


# (od minuty, liczba osób)
DAY = [(0, 0), (60, 2), (180, 0), (210, 3), (360, 1), (420, 2), (600, 0), (660, 0)]


def occupancy(schedule: list[tuple[int, int]], minute: int) -> int:
    people = 0
    for start, n in schedule:
        if minute >= start:
            people = n
    return people


@dataclass
class Result:
    mode: str
    above_min: int = 0                # minut z CO2 >= 1000 ppm, gdy ktoś był w pokoju
    peak: float = 0.0
    switches: int = 0
    fan_min: int = 0                  # minut pracy wentylatora (energia)
    mean_occupied: float = 0.0
    trace: list[tuple[int, int, float, bool]] = field(default_factory=list)


def simulate(mode: str, room: Room, schedule: list[tuple[int, int]], seed: int, start_co2: float = 450.0) -> Result:
    rng = random.Random(seed)
    t0 = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
    length = schedule[-1][0]
    c, fan, since = start_co2, False, None
    history: list[tuple[datetime, float]] = []
    res, occupied = Result(mode), []
    for minute in range(length):
        now = t0 + minute * STEP
        people = occupancy(schedule, minute)
        reading = c + rng.gauss(0, room.noise)
        history = [(t, v) for t, v in history if now - t < timedelta(minutes=TREND_WINDOW)] + [(now, reading)]
        minutes = ventilation.minutes_to_limit(reading, ventilation.slope(history))
        inp = control.Inputs(co2=reading, minutes_to_limit=minutes, presence=1.0 if people else 0.0, window_open=False)
        d = control.switch(control.State(fan, since), control.co2_decision(inp, mode, fan), now,
                           control.RULES["co2_ventilation"]["min_switch"])
        if d is not None:
            fan, since = d.on, now
            res.switches += 1
        res.trace.append((minute, people, c, fan))
        if people:
            occupied.append(c)
            res.above_min += c >= control.CO2_ON
        res.peak = max(res.peak, c)
        res.fan_min += fan
        c = room.step(c, people, fan)
    res.mean_occupied = statistics.fmean(occupied) if occupied else 0.0
    return res


def compare(runs: int = 20, room: Room | None = None, schedule=None) -> dict[str, list[Result]]:
    room, schedule = room or Room(), schedule or DAY
    return {mode: [simulate(mode, room, schedule, seed) for seed in range(runs)]
            for mode in (control.REACTIVE, control.PREDICTIVE)}


def summary(results: dict[str, list[Result]]) -> str:
    rows = [f"{'tryb':<12} {'min >=1000 ppm':>15} {'szczyt ppm':>11} {'śr. ppm (zajęty)':>17} "
            f"{'przełączeń':>11} {'wentylator min':>15}"]
    for mode, rs in results.items():
        m = lambda f: statistics.fmean(f(r) for r in rs)
        rows.append(f"{mode:<12} {m(lambda r: r.above_min):>15.1f} {m(lambda r: r.peak):>11.0f} "
                    f"{m(lambda r: r.mean_occupied):>17.0f} {m(lambda r: r.switches):>11.1f} {m(lambda r: r.fan_min):>15.1f}")
    return "\n".join(rows)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--runs", type=int, default=20, help="liczba przebiegów z różnym szumem czujnika")
    p.add_argument("--volume", type=float, default=Room.volume, help="kubatura pokoju [m3]")
    p.add_argument("--fan", type=float, default=Room.fan_flow, help="wydajność wentylatora [m3/min]")
    p.add_argument("--csv", help="zapisz przebieg pierwszego przebiegu obu trybów (minuta, osoby, CO2, wentylator)")
    a = p.parse_args()
    room = Room(volume=a.volume, fan_flow=a.fan)
    results = compare(a.runs, room)
    print(f"Pokój {room.volume:.0f} m3, wentylator {room.fan_flow * 60:.0f} m3/h, {a.runs} przebiegów, "
          f"{DAY[-1][0]} min dnia pracy\n")
    print(summary(results))
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["mode", "minute", "people", "co2", "fan"])
            for mode, rs in results.items():
                for minute, people, c, fan in rs[0].trace:
                    w.writerow([mode, minute, people, round(c, 1), int(fan)])


if __name__ == "__main__":
    main()
