from datetime import datetime, timedelta, timezone

from evaluation.metrics import find_outages, seq_stats


def test_seq_stats_counts_losses_and_restarts():
    s = seq_stats([0, 1, 2, 5, 6, 0, 1, 3])
    assert (s.received, s.lost, s.restarts) == (8, 3, 1)  # 3,4 i 2 zgubione; spadek 6 -> 0 to restart
    assert abs(s.delivery - 8 / 11) < 1e-9


def test_seq_stats_empty_and_perfect():
    assert seq_stats([]).delivery == 1.0
    assert seq_stats(list(range(100))).lost == 0


def test_find_outages():
    t0 = datetime(2026, 11, 3, tzinfo=timezone.utc)
    arrivals = [t0 + timedelta(seconds=10 * i) for i in range(10)]
    after = arrivals[-1] + timedelta(minutes=60)
    arrivals += [after + timedelta(seconds=i) for i in range(5)]
    out = find_outages(arrivals)
    assert len(out) == 1
    assert out[0].start == arrivals[9] and out[0].end == after
    assert out[0].minutes == 60
