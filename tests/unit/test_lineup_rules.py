from ffagent.analysis.lineup import Candidate, optimize_lineup
from ffagent.analysis.lineup_rules import (
    Choice,
    annotate,
    choices_from,
    mark_locks,
    matchup_mode,
    resolve,
    split_moves,
    volatility,
)
from ffagent.domain.models import Player, Position, Slot
from ffagent.sources.stats import Recent

SLOTS = [Slot.QB, Slot.RB, Slot.WR, Slot.TE, Slot.FLEX]


def P(id, pos, rank=None, depth=1, team="BUF"):
    return Player(id=id, name=id, positions=[pos], team=team, ros_pos_rank=rank, depth_order=depth, depth_position=str(pos))


def C(player, pts, slot=None, recent=None, available=True):
    return Candidate(player=player, points=pts, current_slot=slot, available=available, recent=recent)


def rec(*pts):
    return Recent(weeks=len(pts), points=list(pts), avg_points=sum(pts) / len(pts), snap_share=None, targets_per_game=None)


def test_lock_starts_even_with_a_zero_projection():
    star = C(P("star", Position.WR, rank=3), 0.0, Slot.BN)       # source has not updated him yet
    cands = [C(P("qb", Position.QB), 20, Slot.QB), C(P("rb", Position.RB), 12, Slot.RB),
             C(P("wr1", Position.WR), 11, Slot.WR), C(P("te", Position.TE), 9, Slot.TE),
             C(P("wr2", Position.WR, rank=40), 8, Slot.FLEX), star]
    assert [c.player.id for c in mark_locks(cands, SLOTS)] == ["star"]
    r = optimize_lineup(SLOTS, cands, close_margin=2.0)
    assert ("star", "wr2", Slot.FLEX) in r.moves
    corrections, close = split_moves(r, cands)
    assert corrections == [("star", "wr2", Slot.FLEX)] and close == []


def test_unavailable_players_are_never_locks():
    out = C(P("star", Position.RB, rank=1), 0.0, Slot.BN, available=False)
    assert mark_locks([out], SLOTS) == [] and not out.must_start


def test_a_lock_does_not_bench_a_much_better_projection():
    base = [C(P("qb", Position.QB), 20, Slot.QB), C(P("wr1", Position.WR), 11, Slot.WR), C(P("te", Position.TE), 9, Slot.TE),
            C(P("rb1", Position.RB), 15.9, Slot.RB), C(P("wr2", Position.WR), 12.0, Slot.FLEX)]
    far = C(P("lock", Position.RB, rank=13), 7.5, Slot.BN)
    assert mark_locks(base + [far], SLOTS) == [] and not far.must_start      # 4.5 behind the flex starter: stays on the bench
    near = C(P("lock2", Position.RB, rank=13), 9.9, Slot.BN)
    assert [c.player.id for c in mark_locks(base + [near], SLOTS)] == ["lock2"]   # 2.1 behind: forced in
    r = optimize_lineup(SLOTS, base + [near], close_margin=2.0)
    assert ("lock2", "wr2", Slot.FLEX) in r.moves


def test_a_lock_already_starting_is_flagged_so_it_is_never_a_close_call():
    cands = [C(P("qb", Position.QB), 20, Slot.QB), C(P("rb", Position.RB, rank=2), 12, Slot.RB), C(P("rb2", Position.RB), 10.5, Slot.BN),
             C(P("wr1", Position.WR), 11, Slot.WR), C(P("te", Position.TE), 9, Slot.TE), C(P("wr2", Position.WR), 12, Slot.FLEX)]
    assert [c.player.id for c in mark_locks(cands, SLOTS)] == ["rb"]
    r = optimize_lineup(SLOTS, cands, close_margin=2.0)
    assert r.moves == []
    assert [c.label for c in choices_from(r, cands, SLOTS, [])] == ["FLEX"]  # rb vs rb2 (1.5 apart) is not offered: rb is a lock



def test_split_moves_keeps_corrections_and_hands_over_close_calls():
    cur = C(P("a", Position.WR), 10.0, Slot.FLEX)
    close = C(P("b", Position.WR), 11.5, Slot.BN)
    cands = [C(P("qb", Position.QB), 20, Slot.QB), C(P("rb", Position.RB), 12, Slot.RB),
             C(P("wr1", Position.WR), 11, Slot.WR), C(P("te", Position.TE), 9, Slot.TE), cur, close]
    r = optimize_lineup(SLOTS, cands, close_margin=2.0)
    corrections, closes = split_moves(r, cands, margin=2.0)
    assert corrections == [] and closes == [("b", "a", Slot.FLEX)]
    ch = [c for c in choices_from(r, cands, SLOTS, closes) if c.slot is Slot.FLEX]
    assert len(ch) == 1 and ch[0].label == "FLEX" and ch[0].current_id == "a" and ch[0].margin == 1.5
    assert ch[0].chosen.player.id == "b" and ch[0].alternative.player.id == "a"
    # the same move is a correction once the gap is clear
    close.points = 13.0
    r = optimize_lineup(SLOTS, cands, close_margin=2.0)
    assert split_moves(r, cands, margin=2.0) == ([("b", "a", Slot.FLEX)], [])


def test_choices_include_close_calls_the_current_starter_kept():
    cur = C(P("a", Position.WR), 11.0, Slot.FLEX)
    bench = C(P("b", Position.RB), 10.2, Slot.BN)
    cands = [C(P("qb", Position.QB), 20, Slot.QB), C(P("rb", Position.RB), 12, Slot.RB),
             C(P("wr1", Position.WR), 11, Slot.WR), C(P("te", Position.TE), 9, Slot.TE), cur, bench]
    r = optimize_lineup(SLOTS, cands, close_margin=2.0)
    assert r.moves == []
    ch = choices_from(r, cands, SLOTS, [])
    assert [(c.label, c.chosen.player.id, c.alternative.player.id, c.current_id) for c in ch] == \
        [("RB", "rb", "b", "rb"), ("FLEX", "a", "b", "a")]  # the same bench player is the runner-up at two spots


def test_two_slots_of_the_same_kind_get_their_own_labels_and_current_starters():
    from ffagent.analysis.lineup_rules import current_by_index, slot_labels
    slots = [Slot.QB, Slot.RB, Slot.RB, Slot.FLEX]
    assert slot_labels(slots) == ["QB", "RB1", "RB2", "FLEX"]
    cands = [C(P("qb", Position.QB), 20, Slot.QB), C(P("r1", Position.RB), 15, Slot.RB), C(P("r2", Position.RB), 12, Slot.RB),
             C(P("r3", Position.RB), 11.0, Slot.BN), C(P("w", Position.WR), 12.5, Slot.FLEX)]
    assert current_by_index(slots, cands) == {0: "qb", 1: "r1", 2: "r2", 3: "w"}
    r = optimize_lineup(slots, cands, close_margin=2.0)
    ch = choices_from(r, cands, slots, [])
    assert [(c.label, c.chosen.player.id, c.alternative.player.id, c.current_id) for c in ch] == \
        [("RB2", "r2", "r3", "r2"), ("FLEX", "w", "r3", "w")]


def _choice(slot, a, b, current=None):
    return Choice(slot, str(slot), a, b, round(a.points - b.points, 2), current or a.player.id)


def test_te_outside_top_tier_loses_flex_to_a_wr():
    te = C(P("te2", Position.TE, rank=9), 12.0, Slot.FLEX)
    wr = C(P("wr3", Position.WR, rank=30), 10.5, Slot.BN)
    ch = annotate(_choice(Slot.FLEX, te, wr), "floor")
    assert ch.favors == {"wr3": ["WR/RB over a TE outside the top 5 at FLEX"]}
    assert resolve(ch) == "wr3"
    top = annotate(_choice(Slot.FLEX, C(P("te1", Position.TE, rank=2), 12.0, Slot.FLEX), wr), "floor")
    assert top.favors == {} and resolve(top) == "te1"


def test_ride_the_qb1_on_a_small_edge():
    qb1 = C(P("qb1", Position.QB), 19.2, Slot.QB)
    qb2 = C(P("qb2", Position.QB), 21.0, Slot.BN)
    ch = annotate(_choice(Slot.QB, qb2, qb1, current="qb1"), "floor", qb1_id="qb1")
    assert ch.favors == {"qb1": ["ride my QB1 on a small edge"]} and resolve(ch) == "qb1"
    sf = annotate(_choice(Slot.SUPER_FLEX, qb2, qb1), "floor", qb1_id="qb1")
    assert sf.favors == {}  # the rule is about the QB slot, not superflex


def test_lead_back_over_a_committee_back():
    lead = C(P("lead", Position.RB, depth=1), 9.8, Slot.BN)
    rbc = C(P("rbc", Position.RB, depth=2), 10.4, Slot.FLEX)
    ch = annotate(_choice(Slot.FLEX, rbc, lead), "floor")
    assert ch.favors["lead"] == ["lead back over a committee back (rbc is RB#2 on the depth chart)"]


def test_hot_streak_needs_a_full_window_and_a_real_gap():
    hot = C(P("hot", Position.RB), 10.0, Slot.BN, recent=rec(14, 16, 15))
    meh = C(P("meh", Position.RB), 11.0, Slot.FLEX, recent=rec(10, 12, 11))
    ch = annotate(_choice(Slot.FLEX, meh, hot), "floor")
    assert any(n.startswith("hot streak") for n in ch.favors["hot"])
    short = C(P("short", Position.RB), 10.0, Slot.BN, recent=rec(20, 22))
    assert "short" not in annotate(_choice(Slot.FLEX, meh, short), "floor").favors or \
        not any(n.startswith("hot") for n in annotate(_choice(Slot.FLEX, meh, short), "floor").favors.get("short", []))


def test_floor_mode_favours_the_higher_floor_ceiling_the_higher_ceiling():
    steady = C(P("steady", Position.WR), 11.0, Slot.FLEX, recent=rec(10, 11, 12))
    wild = C(P("wild", Position.WR), 11.5, Slot.BN, recent=rec(2, 25, 5))
    assert volatility(steady.recent) < volatility(wild.recent)
    floor = annotate(_choice(Slot.FLEX, wild, steady, current="steady"), "floor")
    assert list(floor.favors) == ["steady"] and floor.favors["steady"] == ["floor mode: higher floor over the last 3 weeks (worst week 10.0 vs 2.0)"]
    assert resolve(floor) == "steady"
    ceil = annotate(_choice(Slot.FLEX, wild, steady, current="steady"), "ceiling")
    assert list(ceil.favors) == ["wild"] and resolve(ceil) == "wild"
    # two weeks of data, or floors within a point, say nothing
    thin = C(P("thin", Position.TE), 5.7, Slot.BN, recent=rec(4.8, 1.9))
    full = C(P("full", Position.TE), 7.4, Slot.TE, recent=rec(1.8, 11.0, 9.8))
    assert annotate(_choice(Slot.TE, full, thin), "floor").favors == {}


def test_matchup_mode_flips_only_when_far_behind():
    assert matchup_mode(120.0, 110.0) == ("floor", 10.0)
    assert matchup_mode(100.0, 110.0) == ("floor", -10.0)
    assert matchup_mode(100.0, 115.0) == ("ceiling", -15.0)
    assert matchup_mode(100.0, None) == ("floor", None)


def test_resolve_keeps_the_current_starter_when_rules_disagree_or_are_silent():
    a = C(P("a", Position.WR), 11.0, Slot.FLEX)
    b = C(P("b", Position.WR), 10.0, Slot.BN)
    ch = _choice(Slot.FLEX, a, b, current="b")
    assert resolve(ch) == "b"
    ch.favors = {"a": ["x"], "b": ["y"]}
    assert resolve(ch) == "b"
