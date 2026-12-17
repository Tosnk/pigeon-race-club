"""Season model: generates races from ground truth, the faulty event stream the timers
would send, and the answer the app must give.

The oracle (`expected`) is computed from the *true* arrival times the generator chose,
not from timer clocks, so it is an independent check of app/results.py.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

RESET_CLOCK = datetime(2000, 1, 1, tzinfo=timezone.utc)  # what a timer shows after a cut


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Bird:
    ring: str  # current ring
    loft_id: str
    speed: float  # m/min, the bird's typical speed
    reliability: float  # chance to come home within the race


@dataclass
class Timer:
    timer_id: str
    seq: int = 0
    offset: timedelta = timedelta(0)  # true - clock
    cut_pending_check: bool = False

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq


@dataclass
class Scenario:
    race_id: str
    events: list[dict]  # delivery order, duplicates included
    expected: list[dict]
    notes: list[str] = field(default_factory=list)


class Season:
    def __init__(self, seed: int = 1, tag: str = "", lofts: int = 5, birds_per_loft: int = 6,
                 seq_base: int = 0):
        self.rng = random.Random(seed)
        self.tag = tag
        self.lofts = [f"{tag}L{i + 1}" for i in range(lofts)]
        self.timers = {l: Timer(f"{tag}T-{l}", seq=seq_base) for l in self.lofts}
        self.birds: list[Bird] = []
        n = 0
        for l in self.lofts:
            for _ in range(birds_per_loft):
                n += 1
                self.birds.append(Bird(f"{tag}UA-26-{n:04d}", l,
                                       speed=self.rng.uniform(900, 1500),
                                       reliability=self.rng.uniform(0.75, 0.98)))
        self.n_rings = n
        self.race_no = 0

    def _new_ring(self) -> str:
        self.n_rings += 1
        return f"{self.tag}UA-26-{self.n_rings:04d}"

    # ---------------------------------------------------------------------------

    def race(self, release: datetime, faults: bool = True) -> Scenario:
        rng = self.rng
        self.race_no += 1
        race_id = f"{self.tag}race-{release:%Y%m%d-%H%M}-{self.race_no}"
        notes: list[str] = []
        distances = {l: rng.randint(60, 300) * 1000 + rng.randint(0, 999) for l in self.lofts}
        entered = [b for b in self.birds if rng.random() < 0.8]
        entries = [{"ring": b.ring, "loft_id": b.loft_id} for b in entered]
        race_ev = {"type": "race", "race_id": race_id, "release_at": iso(release),
                   "entries": entries, "distances_m": distances}

        # ----- what physically happens: (true_time, loft, kind, payload)
        happen: list[tuple[datetime, str, str, dict]] = []
        late_ring_events: list[dict] = []
        entry_ring = {b.ring: b.ring for b in entered}  # current ring -> entry ring
        sent_replacement: dict[str, bool] = {}

        # Ring lost after entry, before the race: bird wears a new ring today.
        if faults:
            for b in rng.sample(entered, k=min(2, len(entered))):
                old, new = b.ring, self._new_ring()
                b.ring = new
                entry_ring[new] = entry_ring.pop(old)
                told = rng.random() < 0.6
                sent_replacement[new] = told
                notes.append(f"{entry_ring[new]} wears {new}; owner "
                             f"{'reports it late' if told else 'forgot to report it'}")
                if told:
                    late_ring_events.append({"type": "ring_replaced", "old_ring": old,
                                             "new_ring": new})

        true_first: dict[str, datetime] = {}
        for b in entered:
            if faults and rng.random() < 0.6:  # in the loft before transport
                t = release - timedelta(minutes=rng.randint(30, 300))
                happen.append((t, b.loft_id, "arrival", {"ring": b.ring}))
            if rng.random() > b.reliability:
                notes.append(f"{entry_ring[b.ring]} got lost")
                continue
            minutes = distances[b.loft_id] / (b.speed * rng.uniform(0.85, 1.1))
            t = release + timedelta(seconds=round(minutes * 60))
            true_first[b.ring] = t
            happen.append((t, b.loft_id, "arrival", {"ring": b.ring}))
            if faults and rng.random() < 0.4:  # goes out and comes back again
                happen.append((t + timedelta(minutes=rng.randint(1, 90)), b.loft_id,
                               "arrival", {"ring": b.ring}))
        if faults:
            for b in [b for b in self.birds if b not in entered][:3]:  # not entered
                happen.append((release + timedelta(minutes=rng.randint(30, 400)), b.loft_id,
                               "arrival", {"ring": b.ring}))

        # Power cuts: 1-2 timers lose power somewhere around the race; a judge checks
        # the clock some time later.
        cut_lofts = rng.sample(self.lofts, k=rng.randint(1, 2)) if faults else []
        for l in cut_lofts:
            n_cuts = rng.choice([1, 1, 2])
            t = release + timedelta(minutes=rng.randint(-120, 150))
            for _ in range(n_cuts):
                happen.append((t, l, "power_on", {}))
                check_t = t + timedelta(minutes=rng.randint(20, 240))
                happen.append((check_t, l, "clock_check", {}))
                t = check_t + timedelta(minutes=rng.randint(5, 60))
            notes.append(f"power cut x{n_cuts} at {l}")

        # ----- timers turn physical events into messages, in true-time order
        happen.sort(key=lambda h: (h[0], h[2] != "power_on"))
        msgs_by_timer: dict[str, list[dict]] = {}
        for t, loft, kind, extra in happen:
            tm = self.timers[loft]
            if kind == "power_on":
                tm.offset = t - RESET_CLOCK - timedelta(seconds=rng.randint(0, 5))
            clock = t - tm.offset
            m = {"type": kind, "timer_id": tm.timer_id, "seq": tm.next_seq(), "clock": iso(clock)}
            if kind == "arrival":
                m.update(race_id=race_id, ring=extra["ring"])
            if kind == "clock_check":
                m["true_time"] = iso(t)
            msgs_by_timer.setdefault(tm.timer_id, []).append(m)

        # ----- delivery chaos
        stream = [race_ev] + [m for ms in msgs_by_timer.values() for m in ms]
        if faults:
            rng.shuffle(stream)
            silent = rng.choice(list(msgs_by_timer))  # one timer delivers hours late
            stream = [m for m in stream if m.get("timer_id") != silent] + msgs_by_timer[silent]
            notes.append(f"timer {silent} silent, sends everything at the end")
            stream += late_ring_events
            stream += [m for m in rng.sample(stream, k=len(stream) // 6)]  # retries
        else:
            stream += late_ring_events

        # ----- oracle
        speeds = []
        for ring, t in true_first.items():
            if sent_replacement.get(ring) is False:
                continue  # nobody can know this bird is in the race
            e = entry_ring[ring]
            loft = next(x["loft_id"] for x in entries if x["ring"] == e)
            sp = Fraction(distances[loft]) * 60 / Fraction(int((t - release).total_seconds()))
            speeds.append((sp, e))
        speeds.sort(key=lambda x: (-x[0], x[1]))
        expected = [{"ring": r, "speed_m_per_min": round2(s)} for s, r in speeds]
        return Scenario(race_id, stream, expected, notes)


def round2(x: Fraction) -> float:
    q = Decimal(x.numerator) / Decimal(x.denominator)
    return float(q.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
