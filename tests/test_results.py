"""Race rules, one scenario per test, written as the club would tell it."""
from app.events import EventAdapter
from app.results import compute, round_half_up
from fractions import Fraction

RELEASE = "2026-06-01T06:00:00Z"


def ev(**kw):
    return EventAdapter.validate_python(kw)


def race(entries=(("R1", "A"),), distances=None, race_id="r1", release=RELEASE):
    return ev(type="race", race_id=race_id, release_at=release,
              entries=[{"ring": r, "loft_id": l} for r, l in entries],
              distances_m=distances or {"A": 60000, "B": 120000})


def arr(seq, ring, clock, timer="TA", race_id="r1"):
    return ev(type="arrival", timer_id=timer, seq=seq, race_id=race_id, ring=ring, clock=clock)


def power_on(seq, clock, timer="TA"):
    return ev(type="power_on", timer_id=timer, seq=seq, clock=clock)


def check(seq, clock, true_time, timer="TA"):
    return ev(type="clock_check", timer_id=timer, seq=seq, clock=clock, true_time=true_time)


def ring(old, new):
    return ev(type="ring_replaced", old_ring=old, new_ring=new)


def results(r, timer_events, rings=()):
    return compute(r, timer_events, rings).results


# ------------------------------------------------------------------- the basic rule

def test_speed_is_distance_over_minutes():
    # 60 km in 60 minutes = 1000 m/min
    assert results(race(), [arr(1, "R1", "2026-06-01T07:00:00Z")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


def test_fastest_first_and_rounded_to_two_places():
    r = race(entries=[("R1", "A"), ("R2", "B")])
    out = results(r, [
        arr(1, "R1", "2026-06-01T07:00:07Z"),  # 60000 / 60.1166.. min
        arr(1, "R2", "2026-06-01T07:00:00Z", timer="TB"),  # 120000 / 60 = 2000
    ])
    assert out == [{"ring": "R2", "speed_m_per_min": 2000.0},
                   {"ring": "R1", "speed_m_per_min": 998.06}]


def test_rounding_is_half_up_not_bankers():
    assert round_half_up(Fraction(100125, 100)) == 1001.25
    assert round_half_up(Fraction(1001125, 1000)) == 1001.13  # banker's would give 1001.12
    assert round_half_up(Fraction(1001135, 1000)) == 1001.14


def test_only_entered_birds_are_listed():
    out = results(race(), [arr(1, "R1", "2026-06-01T07:00:00Z"),
                           arr(2, "STRANGER", "2026-06-01T06:30:00Z")])
    assert [x["ring"] for x in out] == ["R1"]


def test_bird_that_never_arrived_is_not_listed():
    r = race(entries=[("R1", "A"), ("R2", "A")])
    assert [x["ring"] for x in results(r, [arr(1, "R1", "2026-06-01T07:00:00Z")])] == ["R1"]


# ------------------------------------------------------- which arrival is the flight

def test_arrival_before_release_is_ignored():
    # The bird was in its loft in the morning, then taken to the release point.
    out = results(race(), [arr(1, "R1", "2026-06-01T04:00:00Z"),
                           arr(2, "R1", "2026-06-01T07:00:00Z")])
    assert out == [{"ring": "R1", "speed_m_per_min": 1000.0}]


def test_arrival_exactly_at_release_is_not_a_flight():
    assert results(race(), [arr(1, "R1", RELEASE)]) == []


def test_re_entries_after_first_arrival_are_ignored():
    out = results(race(), [arr(3, "R1", "2026-06-01T09:00:00Z"),
                           arr(2, "R1", "2026-06-01T07:00:00Z"),
                           arr(4, "R1", "2026-06-01T07:30:00Z")])
    assert out == [{"ring": "R1", "speed_m_per_min": 1000.0}]


def test_arrival_tagged_with_other_race_is_ignored():
    out = results(race(), [arr(1, "R1", "2026-06-01T06:30:00Z", race_id="other"),
                           arr(2, "R1", "2026-06-01T07:00:00Z")])
    assert out == [{"ring": "R1", "speed_m_per_min": 1000.0}]


# ------------------------------------------------------------------- idempotency

def test_duplicate_events_change_nothing():
    a = arr(1, "R1", "2026-06-01T07:00:00Z")
    assert results(race(), [a, a, a]) == results(race(), [a])


def test_same_timer_seq_twice_first_stored_wins():
    # A retry with the same (timer, seq) is the same event, even if a field differs.
    out = results(race(), [arr(1, "R1", "2026-06-01T07:00:00Z"),
                           arr(1, "R1", "2026-06-01T06:40:00Z")])
    assert out == [{"ring": "R1", "speed_m_per_min": 1000.0}]


# ------------------------------------------------------------ clocks & power cuts

def test_clock_after_power_cut_is_corrected_by_judge_check():
    # Power cut at true 06:30; clock restarts at 2000-01-01T00:00.
    # Bird arrives at true 07:00 (clock 00:30). Judge later: clock 01:00 = true 07:30.
    evs = [power_on(5, "2000-01-01T00:00:00Z"),
           arr(6, "R1", "2000-01-01T00:30:00Z"),
           check(7, "2000-01-01T01:00:00Z", "2026-06-01T07:30:00Z")]
    assert results(race(), evs) == [{"ring": "R1", "speed_m_per_min": 1000.0}]


def test_clock_check_arriving_first_still_applies():
    evs = [check(7, "2000-01-01T01:00:00Z", "2026-06-01T07:30:00Z"),
           arr(6, "R1", "2000-01-01T00:30:00Z"),
           power_on(5, "2000-01-01T00:00:00Z")]
    assert results(race(), evs) == [{"ring": "R1", "speed_m_per_min": 1000.0}]


def test_check_from_a_later_power_cycle_does_not_apply():
    # Two cuts. The bird arrived in cycle 1, only cycle 2 was checked.
    evs = [power_on(5, "2000-01-01T00:00:00Z"),
           arr(6, "R1", "2000-01-01T00:30:00Z"),
           power_on(8, "2000-01-01T00:00:00Z"),
           check(9, "2000-01-01T00:10:00Z", "2026-06-01T10:00:00Z")]
    rep = compute(race(), evs)
    assert rep.results == []
    assert rep.birds[0].status == "pending_clock_check"


def test_before_first_power_cut_clock_is_right():
    evs = [arr(1, "R1", "2026-06-01T07:00:00Z"),
           power_on(2, "2000-01-01T00:00:00Z")]  # no check yet, but irrelevant
    assert results(race(), evs) == [{"ring": "R1", "speed_m_per_min": 1000.0}]


def test_unchecked_reentry_after_known_arrival_does_not_block_result():
    # Known arrival at 07:00, then a power cut, then a re-entry with unknown time.
    # The re-entry is after the 07:00 arrival (by seq), so it cannot be the first one.
    evs = [arr(1, "R1", "2026-06-01T07:00:00Z"),
           power_on(2, "2000-01-01T00:00:00Z"),
           arr(3, "R1", "2000-01-01T00:20:00Z")]
    assert results(race(), evs) == [{"ring": "R1", "speed_m_per_min": 1000.0}]


def test_unchecked_arrival_known_to_be_before_release_is_ignored():
    # Cut at night, unknown-time arrival (bird in loft before transport), then a judge
    # check at 05:00 true (before release), then the real arrival.
    evs = [power_on(1, "2000-01-01T00:00:00Z"),
           arr(2, "R1", "2000-01-01T00:10:00Z"),
           power_on(3, "2000-01-01T00:00:00Z"),
           check(4, "2000-01-01T00:01:00Z", "2026-06-01T05:00:00Z"),
           arr(5, "R1", "2000-01-01T02:00:00Z")]  # = true 07:00 (+04:59 offset... see below)
    # offset of cycle 2 = 05:00 - 00:01 = 04:59 -> arrival at 06:59 true, 59 min flight
    out = results(race(), evs)
    assert out == [{"ring": "R1", "speed_m_per_min": round_half_up(Fraction(60000, 59))}]


def test_unchecked_arrival_that_may_be_first_makes_bird_pending():
    evs = [power_on(1, "2000-01-01T00:00:00Z"),
           arr(2, "R1", "2000-01-01T01:00:00Z")]
    rep = compute(race(), evs)
    assert rep.results == [] and rep.birds[0].status == "pending_clock_check"


def test_clock_checks_on_other_timers_do_not_mix():
    evs = [power_on(1, "2000-01-01T00:00:00Z", timer="TA"),
           arr(2, "R1", "2000-01-01T01:00:00Z", timer="TA"),
           check(3, "2000-01-01T05:00:00Z", "2026-06-01T05:00:00Z", timer="TB")]
    assert compute(race(), evs).birds[0].status == "pending_clock_check"


def test_judge_check_before_any_cut_is_trusted_over_the_assumption():
    # A loft whose clock was 10 minutes fast before any power cut (cheating or not):
    # the judge's true_time is the ground truth.
    evs = [arr(1, "R1", "2026-06-01T07:10:00Z"),
           check(2, "2026-06-01T08:10:00Z", "2026-06-01T08:00:00Z")]
    assert results(race(), evs) == [{"ring": "R1", "speed_m_per_min": 1000.0}]


# ------------------------------------------------------------------- ring changes

def test_bird_found_under_new_ring():
    evs = [arr(1, "R1-NEW", "2026-06-01T07:00:00Z")]
    assert results(race(), evs, [ring("R1", "R1-NEW")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


def test_chain_of_replacements():
    evs = [arr(1, "R1-C", "2026-06-01T07:00:00Z")]
    assert results(race(), evs, [ring("R1-B", "R1-C"), ring("R1", "R1-B")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


def test_entered_with_new_ring_old_ring_arrivals_still_count():
    # Owner entered the bird with the new ring; replacement after the race,
    # reported in the opposite direction. Any ring of the bird is the bird.
    evs = [arr(1, "R1-OLD", "2026-06-01T07:00:00Z")]
    assert results(race(entries=[("R1", "A")]), evs, [ring("R1-OLD", "R1")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


def test_forgotten_replacement_leaves_bird_out_but_reported():
    rep = compute(race(), [arr(1, "R1-NEW", "2026-06-01T07:00:00Z")])
    assert rep.results == []
    assert [a.ring_seen for a in rep.unmatched] == ["R1-NEW"]


def test_replacement_after_race_does_not_break_result():
    evs = [arr(1, "R1", "2026-06-01T07:00:00Z"), arr(9, "R1-NEW", "2026-06-05T07:00:00Z")]
    assert results(race(), evs, [ring("R1", "R1-NEW")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


# ------------------------------------------------------------------ odd race data

def test_loft_without_distance_is_not_ranked():
    r = race(entries=[("R1", "Z")])
    rep = compute(r, [arr(1, "R1", "2026-06-01T07:00:00Z")])
    assert rep.results == [] and rep.birds[0].status == "no_distance"


def test_numeric_loft_ids_match_string_distance_keys():
    r = ev(type="race", race_id="r1", release_at=RELEASE,
           entries=[{"ring": "R1", "loft_id": 7}], distances_m={"7": 60000})
    assert results(r, [arr(1, "R1", "2026-06-01T07:00:00Z")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


def test_timestamps_with_offset_are_normalised():
    assert results(race(), [arr(1, "R1", "2026-06-01T10:00:00+03:00")]) == [
        {"ring": "R1", "speed_m_per_min": 1000.0}]


def test_ties_broken_by_ring_for_stable_output():
    r = race(entries=[("R2", "A"), ("R1", "A")])
    out = results(r, [arr(1, "R2", "2026-06-01T07:00:00Z"),
                      arr(2, "R1", "2026-06-01T07:00:00Z")])
    assert [x["ring"] for x in out] == ["R1", "R2"]
