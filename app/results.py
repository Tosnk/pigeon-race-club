"""Race results from raw events. Pure: no I/O, no clock, no randomness.

The whole rulebook is in this file. Read top to bottom:

1. Timer clocks   - turn a timer's `clock` into true time (power cuts reset the clock).
2. Ring identity  - follow `ring_replaced` so a bird is found under its new ring.
3. Flight time    - first arrival strictly after release, per bird.
4. Speed          - distance / minutes, exact, rounded half-up to 0.01 at the end.

Because results are recomputed from the full set of stored events on every read, the
order in which events arrived, duplicates and hours-late batches do not matter.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Iterable, Optional

from .events import ArrivalEvent, ClockCheckEvent, PowerOnEvent, RaceEvent, RingReplacedEvent

# --------------------------------------------------------------------------- 1. clocks


class TimerClock:
    """Maps (seq, clock) of one timer to true time.

    Facts from the brief:
    * the clock runs at the right speed, so within one power cycle
      `true = clock + offset` with a constant offset;
    * before the first power cut the clock is right (offset 0);
    * after a cut the clock resets and the timer sends `power_on`; later a judge's
      `clock_check` gives (clock, true_time) and so the offset of that cycle;
    * `seq` grows within a timer, so it orders a timer's events in real time, across
      power cycles too (it cannot restart: (timer_id, seq) is unique).

    A power cycle ("segment") is identified by how many `power_on` events have a
    smaller seq. A `power_on` itself belongs to the cycle it starts.
    """

    def __init__(self, events: Iterable):
        evs = list(events)
        self.power_on_seqs = sorted(e.seq for e in evs if isinstance(e, PowerOnEvent))
        checks: dict[int, list[tuple[int, timedelta]]] = {}
        for e in evs:
            if isinstance(e, ClockCheckEvent):
                checks.setdefault(self.segment(e), []).append((e.seq, e.true_time - e.clock))
        self._checks = {k: sorted(v) for k, v in checks.items()}
        # Anchors: (seq, true time) points we know for sure. Used to place events whose
        # own cycle has no clock_check yet (see FlightTime below).
        anchors = [(e.seq, e.true_time) for e in evs if isinstance(e, ClockCheckEvent)]
        for e in evs:
            if isinstance(e, (ArrivalEvent, PowerOnEvent)):
                t = self.true_time(e)
                if t is not None:
                    anchors.append((e.seq, t))
        self.anchors = sorted(anchors)

    def segment(self, ev) -> int:
        return bisect.bisect_right(self.power_on_seqs, ev.seq)

    def offset(self, ev) -> Optional[timedelta]:
        seg = self.segment(ev)
        checks = self._checks.get(seg)
        if checks:
            # Normally all checks of one cycle agree. If they do not, trust the one
            # nearest to the event in seq: it is the least affected by any drift.
            return min(checks, key=lambda c: (abs(c[0] - ev.seq), c[0]))[1]
        if seg == 0:
            return timedelta(0)
        return None  # clock was reset and nobody has checked it yet

    def true_time(self, ev) -> Optional[datetime]:
        off = self.offset(ev)
        return None if off is None else ev.clock + off

    def bounds(self, seq: int) -> tuple[Optional[datetime], Optional[datetime]]:
        """Known true-time interval for an event with unknown time, from its neighbours."""
        lo = hi = None
        for s, t in self.anchors:
            if s < seq:
                lo = t if lo is None else max(lo, t)
            elif s > seq:
                hi = t if hi is None else min(hi, t)
        return lo, hi


# --------------------------------------------------------------------- 2. ring identity


class RingBook:
    """Rings that belong to the same bird, from `ring_replaced` events.

    Rings linked by replacements form one bird (union-find). The event carries no
    timestamp and may arrive late, so we do not reason about *when* the ring changed:
    rings are not changed during a race (brief), so whichever ring the bird wore, its
    first post-release arrival is the same physical event.
    """

    def __init__(self, replacements: Iterable[RingReplacedEvent]):
        self._parent: dict[str, str] = {}
        for r in replacements:
            if r.old_ring != r.new_ring:
                self._union(r.old_ring, r.new_ring)

    def _find(self, x: str) -> str:
        self._parent.setdefault(x, x)
        while self._parent[x] != x:
            self._parent[x] = self._parent[self._parent[x]]
            x = self._parent[x]
        return x

    def _union(self, a: str, b: str) -> None:
        ra, rb = self._find(a), self._find(b)
        if ra != rb:
            self._parent[rb] = ra

    def same_bird(self, a: str, b: str) -> bool:
        return a == b or self._find(a) == self._find(b)

    def bird(self, ring: str) -> str:
        return self._find(ring)


# ------------------------------------------------------------------ 3-4. flight & speed


@dataclass
class ArrivalView:
    timer_id: str
    seq: int
    ring_seen: str
    clock: datetime
    true_time: Optional[datetime]


@dataclass
class BirdResult:
    ring: str
    loft_id: str
    status: str  # finished | no_arrival | pending_clock_check | no_distance
    distance_m: Optional[float] = None
    arrival: Optional[ArrivalView] = None
    flight_seconds: Optional[float] = None
    speed: Optional[Fraction] = None
    note: str = ""
    arrivals: list[ArrivalView] = field(default_factory=list)

    @property
    def speed_rounded(self) -> Optional[float]:
        return None if self.speed is None else round_half_up(self.speed)


@dataclass
class RaceReport:
    race_id: str
    release_at: datetime
    birds: list[BirdResult]
    unmatched: list[ArrivalView]  # post-release arrivals of rings not in the race

    @property
    def results(self) -> list[dict]:
        """The protocol answer: finishers, fastest first."""
        done = [b for b in self.birds if b.status == "finished"]
        done.sort(key=lambda b: (-b.speed, b.ring))
        return [{"ring": b.ring, "speed_m_per_min": b.speed_rounded} for b in done]


def round_half_up(x: Fraction, places: int = 2) -> float:
    q = Decimal(x.numerator) / Decimal(x.denominator)
    return float(q.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def _exact(x: float) -> Fraction:
    return Fraction(Decimal(str(x)))


def compute(
    race: RaceEvent,
    timer_events: Iterable,
    ring_events: Iterable[RingReplacedEvent] = (),
) -> RaceReport:
    """`timer_events`: every stored arrival/power_on/clock_check of the timers that
    recorded arrivals for this race (other races' events included: they are useful
    clock anchors). Duplicates are tolerated."""
    by_key = {}
    for e in timer_events:
        by_key.setdefault((e.timer_id, e.seq), e)  # first stored copy wins
    evs = list(by_key.values())

    per_timer: dict[str, list] = {}
    for e in evs:
        per_timer.setdefault(e.timer_id, []).append(e)
    clocks = {tid: TimerClock(es) for tid, es in per_timer.items()}
    rings = RingBook(ring_events)

    release = race.release_at
    entry_rings: dict[str, str] = {}  # bird id -> entry ring
    seen_entries, seen_rings = [], set()
    for en in race.entries:
        if en.ring in seen_rings:
            continue  # same ring entered twice: keep the first
        seen_rings.add(en.ring)
        seen_entries.append(en)
        entry_rings.setdefault(rings.bird(en.ring), en.ring)

    # Collect this race's arrivals per entered bird.
    arrivals_by_entry: dict[str, list[ArrivalView]] = {en.ring: [] for en in seen_entries}
    unmatched: list[ArrivalView] = []
    for e in evs:
        if not isinstance(e, ArrivalEvent) or e.race_id != race.race_id:
            continue
        view = ArrivalView(e.timer_id, e.seq, e.ring, e.clock, clocks[e.timer_id].true_time(e))
        if e.ring in arrivals_by_entry:  # exact ring match first
            arrivals_by_entry[e.ring].append(view)
        elif rings.bird(e.ring) in entry_rings:
            arrivals_by_entry[entry_rings[rings.bird(e.ring)]].append(view)
        elif view.true_time is None or view.true_time > release:
            unmatched.append(view)

    birds = [
        _bird_result(en, arrivals_by_entry[en.ring], race, clocks) for en in seen_entries
    ]
    unmatched.sort(key=lambda a: (a.timer_id, a.seq))
    return RaceReport(race.race_id, release, birds, unmatched)


def _bird_result(en, arrivals: list[ArrivalView], race: RaceEvent, clocks) -> BirdResult:
    release = race.release_at
    res = BirdResult(ring=en.ring, loft_id=en.loft_id, status="no_arrival",
                     arrivals=sorted(arrivals, key=lambda a: (a.timer_id, a.seq)))

    known = [a for a in arrivals if a.true_time is not None and a.true_time > release]
    best = min(known, key=lambda a: (a.true_time, a.timer_id, a.seq), default=None)

    # An arrival with unknown time (its power cycle has no clock_check yet) still
    # matters if it could be the first one after release. Neighbouring events with
    # known time bound it: if it surely happened before release, or surely after the
    # best known arrival, it is irrelevant. Otherwise the result is not decidable yet.
    for a in arrivals:
        if a.true_time is not None:
            continue
        lo, hi = clocks[a.timer_id].bounds(a.seq)
        if hi is not None and hi <= release:
            continue
        if best is not None and lo is not None and lo >= best.true_time:
            continue
        res.status = "pending_clock_check"
        res.note = (f"timer {a.timer_id} seq {a.seq}: clock was reset by a power cut and "
                    f"has not been checked by a judge yet")
        return res

    if best is None:
        return res

    dist = race.distances_m.get(en.loft_id)
    if dist is None or dist <= 0:
        res.status = "no_distance"
        res.note = f"no distance for loft {en.loft_id}"
        res.arrival = best
        return res

    seconds = _seconds(best.true_time - release)
    res.status = "finished"
    res.arrival = best
    res.distance_m = dist
    res.flight_seconds = float(seconds)
    res.speed = _exact(dist) * 60 / seconds
    return res


def _seconds(td: timedelta) -> Fraction:
    us = (td.days * 86400 + td.seconds) * 1_000_000 + td.microseconds
    return Fraction(us, 1_000_000)


# ------------------------------------------------------------------- timer audit


def timer_audit(timer_events: Iterable) -> list[dict]:
    """Per power cycle of one timer: what the judge saw. Answers "whose loft cheats
    with time": a non-zero offset in cycle 0 (before any power cut) means the clock was
    wrong although nothing reset it; checks within a cycle that disagree mean the clock
    was moved by hand."""
    by_key = {}
    for e in timer_events:
        by_key.setdefault(e.seq, e)
    evs = sorted(by_key.values(), key=lambda e: e.seq)
    clock = TimerClock(evs)
    cycles: dict[int, dict] = {}
    for e in evs:
        seg = clock.segment(e)
        c = cycles.setdefault(seg, {"cycle": seg, "power_on_seq": None, "checks_s": [],
                                    "arrivals": 0, "unresolved_arrivals": 0})
        if isinstance(e, PowerOnEvent):
            c["power_on_seq"] = e.seq
        elif isinstance(e, ClockCheckEvent):
            c["checks_s"].append((e.true_time - e.clock).total_seconds())
        elif isinstance(e, ArrivalEvent):
            c["arrivals"] += 1
            if clock.true_time(e) is None:
                c["unresolved_arrivals"] += 1
    out = []
    for c in cycles.values():
        flags = []
        if c["cycle"] == 0 and any(abs(x) >= 1 for x in c["checks_s"]):
            flags.append("clock wrong before any power cut")
        if c["checks_s"] and max(c["checks_s"]) - min(c["checks_s"]) >= 1:
            flags.append("judge checks disagree within one cycle")
        if c["unresolved_arrivals"]:
            flags.append("arrivals waiting for a judge check")
        c["flags"] = flags
        out.append(c)
    return out
