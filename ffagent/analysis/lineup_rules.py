"""Deterministic lineup judgment: the manager's playbook rules that can be written as code.

The optimizer finds the projection-optimal lineup. This layer decides which of its moves are
corrections (clear gains, injuries, byes) and which are close calls that belong to the manager, and
annotates each close call with the playbook rules that favour one side. With the LLM on, the advise
node decides the close calls against the playbook; off, `resolve` applies the rule annotations only.
Thresholds come from config so the code names no league and no person."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import pstdev

from ffagent.analysis.lineup import Candidate, LineupResult
from ffagent.domain.models import Position, Slot

LOCK_RANKS = {Position.QB: 8, Position.RB: 15, Position.WR: 15, Position.TE: 5}  # ROS rank at or above = lock
LOCK_MAX_GAP = 4.0        # a lock does not bench someone who out-projects him by more than this (0 projection excepted)
MIN_FLOOR_GAP = 1.0       # recent floor/ceiling must differ by this much before the rule speaks
JUDGMENT_MARGIN = 2.0     # ppg: a swap below this is a choice, not a correction
UNDERDOG_MARGIN = 15.0    # projected deficit at which the manager switches from floor to ceiling
TOP_TE = 5                # a TE outside this rank loses a flex spot to a WR/RB on a close call
HOT_RATIO = 1.2           # 3-week average this far above projection = hot
FLEX_SLOTS = {Slot.FLEX, Slot.SUPER_FLEX, Slot.REC_FLEX, Slot.WRRB_FLEX}


@dataclass
class Choice:
    """A close call at one slot: the projection's pick vs the best alternative."""
    slot: Slot
    label: str                 # unique per starting spot: "RB1", "RB2", "FLEX" (the id the advise node answers with)
    chosen: Candidate          # what the projections start
    alternative: Candidate
    margin: float              # chosen.points - alternative.points (>= 0, <= JUDGMENT_MARGIN)
    current_id: str | None     # who starts at this slot right now (None: slot empty)
    favors: dict[str, list[str]] = field(default_factory=dict)   # player id -> playbook rule notes

    @property
    def ids(self) -> set[str]:
        return {self.chosen.player.id, self.alternative.player.id}

    def pick(self, player_id: str) -> Candidate:
        return self.chosen if player_id == self.chosen.player.id else self.alternative

    def other(self, player_id: str) -> Candidate:
        return self.alternative if player_id == self.chosen.player.id else self.chosen


def mark_locks(cands: list[Candidate], slots: list[Slot], ranks: dict[Position, int] | None = None,
               max_gap: float = LOCK_MAX_GAP) -> list[Candidate]:
    """Flag the manager's locks: available players ranked at or above the lock threshold. A lock the
    projections already start is simply never a close call. A lock they bench is forced in when his
    projection is missing (0: the source has not caught up) or when the starter he would displace is
    within `max_gap` of him; a lock is a stud, not a licence to bench a much better projection."""
    from ffagent.analysis.lineup import optimize_lineup
    ranks = LOCK_RANKS if ranks is None else ranks
    locks = [c for c in cands if c.available and c.player.ros_pos_rank is not None and c.player.position in ranks
             and c.player.ros_pos_rank <= ranks[c.player.position]]
    if not locks:
        return []
    base = optimize_lineup(slots, cands, close_margin=0.0)
    starters = {a.player_id: a.points for a in base.assignments if a.player_id}
    out = []
    for c in locks:
        if c.player.id in starters:
            c.must_start = True
            out.append(c)
            continue
        displaceable = [starters[a.player_id] for a in base.assignments
                        if a.player_id and c.player.eligible_for(a.slot) and a.player_id not in {x.player.id for x in locks}]
        if c.points <= 0 or (displaceable and min(displaceable) - c.points <= max_gap):
            c.must_start = True
            out.append(c)
    return out


def matchup_mode(my_projected: float | None, opp_projected: float | None, underdog_margin: float = UNDERDOG_MARGIN) -> tuple[str, float | None]:
    """('floor' | 'ceiling', my margin). Floor is the default; ceiling only when far behind."""
    if my_projected is None or opp_projected is None:
        return "floor", None
    edge = round(my_projected - opp_projected, 1)
    return ("ceiling" if -edge >= underdog_margin else "floor"), edge


def volatility(recent) -> float | None:
    """Standard deviation of recent weekly points, shown to the advise node as a fact."""
    if recent is None or len(recent.points) < 2:
        return None
    return round(pstdev(recent.points), 1)


def recent_floor(recent) -> float | None:
    """Worst week in the window (needs a full 3-week window): the floor proxy."""
    return None if recent is None or recent.weeks < 3 else min(recent.points)


def recent_ceiling(recent) -> float | None:
    return None if recent is None or recent.weeks < 3 else max(recent.points)


def split_moves(result: LineupResult, cands: list[Candidate], margin: float = JUDGMENT_MARGIN):
    """Moves the optimizer wants, split into corrections (keep) and close calls (hand to judgment).
    A move is a correction when the outgoing player cannot play, when either side is a lock, or when the
    gain is above the judgment margin."""
    by_id = {c.player.id: c for c in cands}
    corrections, close = [], []
    for pin, pout, slot in result.moves:
        cin, cout = by_id[pin], by_id.get(pout) if pout else None
        if cout is None or not cout.available or cin.must_start or cout.must_start or cin.points - cout.points > margin:
            corrections.append((pin, pout, slot))
        else:
            close.append((pin, pout, slot))
    return corrections, close


def slot_labels(slots: list[Slot]) -> list[str]:
    """RB, RB -> RB1, RB2; a slot that appears once keeps its name."""
    total, seen, out = Counter(slots), Counter(), []
    for slot in slots:
        seen[slot] += 1
        out.append(f"{slot}{seen[slot]}" if total[slot] > 1 else str(slot))
    return out


def current_by_index(slots: list[Slot], cands: list[Candidate]) -> dict[int, str]:
    """Who starts at each slot index right now (same pairing the optimizer uses)."""
    cur, used = {}, set()
    for i, slot in enumerate(slots):
        for c in cands:
            if c.current_slot is slot and c.player.id not in used:
                cur[i] = c.player.id
                used.add(c.player.id)
                break
    return cur


def choices_from(result: LineupResult, cands: list[Candidate], slots: list[Slot], close_moves: list,
                 margin: float = JUDGMENT_MARGIN) -> list[Choice]:
    """Every close call, one per starting spot: the close moves (the displaced starter is the alternative)
    plus spots where the projection's pick beats the best bench option by no more than the margin."""
    by_id = {c.player.id: c for c in cands}
    cur, labels = current_by_index(slots, cands), slot_labels(slots)
    starters = {a.player_id for a in result.assignments if a.player_id}
    bench = [c for c in cands if c.available and not c.locked and not c.must_start and c.player.id not in starters]
    displaced = {pin: pout for pin, pout, _ in close_moves if pout not in starters}
    out = []
    for i, slot in enumerate(slots):
        pid = result.assignments[i].player_id if i < len(result.assignments) else None
        if pid is None:
            continue
        c = by_id[pid]
        if c.locked or c.must_start or not c.available:
            continue
        if pid in displaced:
            alt = by_id[displaced[pid]]
        else:
            alt = max((x for x in bench if x.player.eligible_for(slot)), key=lambda x: (x.points, x.player.id), default=None)
            if alt is None or not 0 <= c.points - alt.points <= margin:
                continue
        out.append(Choice(slot, labels[i], c, alt, round(c.points - alt.points, 2), cur.get(i)))
    return out


def annotate(choice: Choice, mode: str, qb1_id: str | None = None, top_te: int = TOP_TE) -> Choice:
    """Attach the playbook rules that favour one side. Each note names the rule in plain words."""
    a, b = choice.chosen, choice.alternative

    def note(c: Candidate, text: str) -> None:
        choice.favors.setdefault(c.player.id, []).append(text)

    for x, y in ((a, b), (b, a)):
        px, py = x.player, y.player
        # WR/RB over a TE outside the top tier at a flex spot.
        if choice.slot in FLEX_SLOTS and py.position is Position.TE and px.position in (Position.RB, Position.WR) \
                and (py.ros_pos_rank is None or py.ros_pos_rank > top_te):
            note(x, f"WR/RB over a TE outside the top {top_te} at {choice.slot}")
        # Ride the QB1 on a small edge.
        if choice.slot is Slot.QB and qb1_id is not None and px.id == qb1_id:
            note(x, "ride my QB1 on a small edge")
        # Lead role over a committee back.
        if px.position is Position.RB and py.position is Position.RB and x.player.is_nfl_starter \
                and py.depth_order is not None and py.depth_order >= 2:
            note(x, f"lead back over a committee back ({py.name} is RB#{py.depth_order} on the depth chart)")
        # Hot: the recent average well above this week's projection, with a full window.
        rx = x.recent
        if rx is not None and rx.weeks >= 3 and x.points > 0 and rx.avg_points >= HOT_RATIO * x.points:
            note(x, f"hot streak: {rx.avg_points:.1f} avg over the last {rx.weeks} vs {x.points} projected")
    # Floor vs ceiling: the higher recent floor when favoured, the higher recent ceiling when far behind.
    if mode == "floor":
        fa, fb = recent_floor(a.recent), recent_floor(b.recent)
        if fa is not None and fb is not None and abs(fa - fb) >= MIN_FLOOR_GAP:
            hi, lo = (a, fa) if fa > fb else (b, fb), min(fa, fb)
            note(hi[0], f"floor mode: higher floor over the last 3 weeks (worst week {hi[1]:.1f} vs {lo:.1f})")
    else:
        ca, cb = recent_ceiling(a.recent), recent_ceiling(b.recent)
        if ca is not None and cb is not None and abs(ca - cb) >= MIN_FLOOR_GAP:
            hi, lo = (a, ca) if ca > cb else (b, cb), min(ca, cb)
            note(hi[0], f"ceiling mode: higher ceiling over the last 3 weeks (best week {hi[1]:.1f} vs {lo:.1f})")
    return choice


def resolve(choice: Choice) -> str | None:
    """Without the LLM: the rules decide only when they all point one way; otherwise keep the current
    starter (a close call is a choice, not a correction)."""
    favored = [pid for pid in choice.ids if choice.favors.get(pid)]
    if len(favored) == 1:
        return favored[0]
    return choice.current_id if choice.current_id in choice.ids else choice.chosen.player.id
