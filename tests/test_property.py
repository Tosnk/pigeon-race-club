"""The rules against the simulator's oracle, over many random seasons.

The oracle knows the *true* arrival times; app/results.py only sees what the timers
sent (reset clocks, duplicates, any order). They must agree on every race.
"""
import random

import pytest

from app.events import EventAdapter
from app.results import compute
from simulator.model import Season, iso
from datetime import datetime, timezone, timedelta


def split(raw_events):
    races, timer, rings = {}, [], []
    for raw in raw_events:
        ev = EventAdapter.validate_python(raw)
        if ev.type == "race":
            races[ev.race_id] = ev
        elif ev.type == "ring_replaced":
            rings.append(ev)
        else:
            timer.append(ev)
    return races, timer, rings


@pytest.mark.parametrize("seed", range(60))
def test_season_matches_oracle(seed):
    season = Season(seed=seed)
    start = datetime(2026, 4, 5, 7, 0, tzinfo=timezone.utc)
    delivered, scenarios = [], []
    for week in range(4):  # a few races share timers, rings and seq counters
        sc = season.race(start + timedelta(days=7 * week))
        delivered += sc.events
        scenarios.append(sc)
    races, timer, rings = split(delivered)
    for sc in scenarios:
        assert compute(races[sc.race_id], timer, rings).results == sc.expected, sc.notes


@pytest.mark.parametrize("seed", range(20))
def test_order_and_duplicates_do_not_matter(seed):
    sc = Season(seed=seed).race(datetime(2026, 5, 1, 7, tzinfo=timezone.utc))
    races, timer, rings = split(sc.events)
    base = compute(races[sc.race_id], timer, rings).results
    rng = random.Random(seed)
    for _ in range(5):
        shuffled = timer + rng.sample(timer, k=len(timer) // 2)
        rng.shuffle(shuffled)
        rr = rings[:] + rings[:]
        rng.shuffle(rr)
        assert compute(races[sc.race_id], shuffled, rr).results == base


def test_clean_race_has_everyone_who_flew():
    sc = Season(seed=3).race(datetime(2026, 5, 1, 7, tzinfo=timezone.utc), faults=False)
    races, timer, rings = split(sc.events)
    assert compute(races[sc.race_id], timer, rings).results == sc.expected
    assert sc.expected
