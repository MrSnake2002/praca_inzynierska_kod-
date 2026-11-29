from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass
class SeqStats:
    received: int  # odebrane wiadomości
    lost: int      # brakujące numery seq między kolejnymi wiadomościami
    restarts: int  # spadki seq (restart adaptera zeruje licznik)

    @property
    def delivery(self) -> float:
        total = self.received + self.lost
        return self.received / total if total else 1.0


def seq_stats(seqs: list[int]) -> SeqStats:
    # po seq, posortowane po czasie pomiaru
    lost = restarts = 0
    for prev, cur in zip(seqs, seqs[1:]):
        if cur > prev + 1:
            lost += cur - prev - 1
        elif cur <= prev:
            restarts += 1
    return SeqStats(len(seqs), lost, restarts)


@dataclass
class Outage:
    start: datetime  # ostatni zapis przed przerwą
    end: datetime    # pierwszy zapis po przerwie

    @property
    def minutes(self) -> float:
        return (self.end - self.start).total_seconds() / 60


def find_outages(arrivals: list[datetime], min_gap: timedelta = timedelta(minutes=5)) -> list[Outage]:
    # ts_db rosnąco
    return [Outage(a, b) for a, b in zip(arrivals, arrivals[1:]) if b - a > min_gap]
