"""Lineup workflow (Thursday lock). One thread per (league, week); reruns resume rather than duplicate."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from ffagent.analysis.context import lineup_candidates
from ffagent.analysis.injuries import verify_lineup
from ffagent.analysis.lineup import Candidate, LineupResult, optimize_lineup
from ffagent.analysis.lineup_rules import (
    Choice,
    annotate,
    choices_from,
    current_by_index,
    mark_locks,
    matchup_mode,
    resolve,
    split_moves,
    volatility,
)
from ffagent.config import LineupConfig
from ffagent.domain.identity import PlayerIndex
from ffagent.domain.models import LeagueRef, Position, ProposedAction, Slot
from ffagent.graphs.common import ReviewState, build_review_graph
from ffagent.graphs.facts import enrich, league_profile, recent_performance, ros_ranks
from ffagent.sources.projections import score

LineupState = ReviewState


class LineupDeps:
    """Everything the graphs need from the outside world, so tests can hand in fixtures."""

    def __init__(self, provider, projections, schedule_for_week, close_margin: float = 1.0, store=None, values=None,
                 trends=None, nfl=None, stats=None, adviser=None, lineup_adviser=None, lineup_rules=None):
        self.provider = provider
        self.projections = projections          # .week(ref, week) -> dict[player_id, Projection]
        self.schedule_for_week = schedule_for_week  # (season, week) -> WeekSchedule
        self.close_margin = close_margin
        self.store = store                      # optional ffagent.store.db.Store
        self.values = values                    # optional ffagent.sources.values.ValueGateway (waivers, trades)
        self.trends = trends                    # optional ffagent.sources.trending.SleeperTrends
        self.nfl = nfl                          # SleeperProvider: NFL facts (depth charts, experience) for any platform
        self.stats = stats                      # optional ffagent.sources.stats.SleeperStats (recent performance)
        self.adviser = adviser                  # optional ffagent.llm.advise.Adviser (waivers)
        self.lineup_adviser = lineup_adviser    # optional ffagent.llm.advise.LineupAdviser (close calls)
        self.lineup_rules = lineup_rules or LineupConfig()  # thresholds for locks / close calls / floor-ceiling


def thread_id(ref: LeagueRef, week: int) -> str:
    return f"lineup:{ref.key}:{ref.season}:{week}"


def _name_ids(text: str, name) -> str:
    """Optimizer messages carry player ids; swap the leading id for a name."""
    head, _, rest = text.partition(" ")
    return f"{name(head)} {rest}" if name(head) != head else text


def load_context(deps: LineupDeps, ref: LeagueRef, week: int, now: datetime):
    settings = deps.provider.settings(ref)
    team = next(t for t in deps.provider.teams(ref) if t.id == ref.my_team_id)
    index = PlayerIndex(deps.provider.players())
    schedule = deps.schedule_for_week(ref.season, week)
    projections = deps.projections.week(ref, week)
    cands = lineup_candidates(team, settings, index, projections, schedule, now)
    return settings, team, index, schedule, cands, projections


def proposals_from(result: LineupResult, cands, index, schedule, ref: LeagueRef, week: int, prefix: str,
                   projections: dict | None = None) -> list[dict]:
    name = lambda pid: index.by_id(pid).name if pid and index.by_id(pid) else (pid or "(empty)")
    src = lambda pid: f" [{projections[pid].source}]" if projections and pid in projections and projections[pid].source else ""
    by_id = {c.player.id: c for c in cands}
    out = []
    for n, (pin, pout, slot) in enumerate(result.moves, 1):
        cin, cout = by_id[pin], by_id.get(pout) if pout else None
        game = schedule.game_for(cin.player.team) if cin.player.team else None
        opp = next((t for t in game.teams if t != cin.player.team), None) if game else None
        ev = [f"{name(pin)} projects {cin.points}{src(pin)} ({cin.player.position}, {cin.player.team} vs {opp or 'bye'})"]
        if cout:
            ev.append(f"{name(pout)} projects {cout.points}{src(pout)}" + (f", {cout.reason}" if cout.reason else ""))
        if cin.must_start and (cout is None or cout.available):   # a lock replacing an Out player needs no explaining
            ev.append(f"lineup lock: ROS {cin.player.position}#{cin.player.ros_pos_rank}"
                      + (", projection missing" if cin.points <= 0 else ", starts whenever active"))
        step = f"{slot}: start {name(pin)}" + (f" (bench {name(pout)})" if pout else "")
        out.append(ProposedAction(
            id=f"{prefix}:{n}", kind="lineup_swap", league_key=ref.key,
            payload={"slot": slot, "player_in": pin, "player_in_name": name(pin), "player_out": pout,
                     "player_out_name": name(pout) if pout else None,
                     "locks_at": game.kickoff.isoformat() if game else None, "step": step},
            rationale=f"Start {name(pin)} at {slot}" + (f" over {name(pout)}" if pout else " (slot is empty)"),
            evidence=ev, deadline=game.kickoff if game else None,
        ).model_dump(mode="json"))
    return out


def sources_line(deps: LineupDeps) -> str | None:
    report = getattr(deps.projections, "report", None)
    if report is None:
        return None
    line = report.line(getattr(deps.projections, "default_name", "platform"))
    if report.unresolved:
        # Few unmatched rows are worth naming (nickname/team mismatches). Many means the platform index
        # only knows rostered players (ESPN), so the rows are simply free agents: just count them.
        if len(report.unresolved) <= 5:
            line += f"; unmatched expert rows: {', '.join(report.unresolved)}"
        else:
            line += f"; {len(report.unresolved)} expert rows not on any known roster"
    return line


def summary_from(result: LineupResult, team, index, schedule) -> dict:
    name = lambda pid: index.by_id(pid).name if pid and index.by_id(pid) else (pid or "(empty)")
    return {"team": team.name, "projected_before": round(result.projected_before, 2),
            "projected_after": round(result.projected_after, 2),
            "warnings": [_name_ids(w, name) for w in result.warnings],
            "flags": [f"{name(pid)} is {status} ({reason})" for pid, status, reason in result.flags],
            "close_calls": [f"{name(a)} over {name(b)} at {s} by {m:.1f}" for a, b, s, m in result.close_calls],
            "first_kickoff": schedule.first_kickoff.isoformat()}


def pending_verification(deps: LineupDeps, ref: LeagueRef, week: int, team, index) -> list[str]:
    """Approved lineup moves from earlier this week that are not reflected in the live lineup."""
    if deps.store is None or ref.my_team_id is None:
        return []
    approved = deps.store.approved_payloads(ref.key, week, "lineup")
    starters: dict = {}
    for e in team.starters:
        starters.setdefault(e.slot, []).append(e.player_id)
    return [p.get("step") or f"{p['slot']}: start {p['player_in_name']}" for p in verify_lineup(approved, starters)]


def my_qb1(cands) -> str | None:
    """The manager's QB1: the best-ranked of his QBs by expert ROS rank, else whoever starts at QB now.
    The rule is about the established starter, not about who happens to be in the slot this week."""
    qbs = [c for c in cands if c.player.position is Position.QB and c.current_slot not in (Slot.IR, Slot.TAXI)]
    ranked = [c for c in qbs if c.player.ros_pos_rank is not None]
    if ranked:
        return min(ranked, key=lambda c: c.player.ros_pos_rank).player.id
    return next((c.player.id for c in qbs if c.current_slot is Slot.QB), None)


def opponent_context(deps: LineupDeps, ref: LeagueRef, week: int, settings, projections: dict) -> tuple[float | None, str | None]:
    """The opponent's projected total from his current starters, under this league's scoring."""
    try:
        m = deps.provider.matchup(ref, week)
        if m.opponent_team_id is None:
            return None, None
        opp = next((t for t in deps.provider.teams(ref) if t.id == m.opponent_team_id), None)
    except Exception:  # noqa: BLE001 - opponent context is a refinement, never a blocker
        return None, None
    if opp is None:
        return None, None
    total = sum(score(projections[e.player_id].stats, settings.scoring)
                for e in opp.starters if e.player_id and e.player_id in projections)
    return round(total, 2), opp.name


def candidate_row(c: Candidate, favors: list[str] | None = None) -> dict:
    pl = c.player
    return {"id": pl.id, "name": pl.name, "pos": str(pl.position), "team": pl.team or "no team", "projected": c.points,
            "ros_pos_rank": pl.ros_pos_rank, "depth_chart": f"{pl.depth_position}#{pl.depth_order}" if pl.depth_order else None,
            "years_exp": pl.years_exp, "injury": str(pl.injury_status) + (f" ({pl.injury_note})" if pl.injury_note else ""),
            "recent": c.recent.line() if c.recent else None, "volatility_sd": volatility(c.recent),
            "lock": c.must_start or None, "rule_notes": favors or []}


def choice_line(ch: Choice, pick: str | None, name) -> str:
    a, b = ch.chosen.player.id, ch.alternative.player.id
    line = f"{name(a)} over {name(b)} at {ch.label} by {ch.margin:.1f}"
    notes = [f"{name(pid)}: {'; '.join(ns)}" for pid, ns in ch.favors.items() if ns]
    if notes:
        line += " — rules: " + " | ".join(notes)
    if pick is not None:
        line += f" → {'keep' if pick == ch.current_id else 'start'} {name(pick)}"
    return line


def judgment_proposals(choices: list[Choice], picks: dict, cands, index, schedule, ref: LeagueRef, prefix: str) -> list[dict]:
    """A lineup_swap for every close call decided against the current starter, with its principle."""
    name = lambda pid: index.by_id(pid).name if pid and index.by_id(pid) else (pid or "(empty)")
    out = []
    for n, ch in enumerate(choices, 1):
        pick = picks.get(ch.label)
        if pick is None or pick[0] == ch.current_id:
            continue
        pid, principle, rationale = pick
        cin, cout = ch.pick(pid), ch.other(pid)
        game = schedule.game_for(cin.player.team) if cin.player.team else None
        ev = [f"{name(cin.player.id)} projects {cin.points}" + (f"; {cin.recent.line()}" if cin.recent else ""),
              f"{name(cout.player.id)} projects {cout.points}" + (f"; {cout.recent.line()}" if cout.recent else ""),
              f"close call: {abs(cin.points - cout.points):.1f} ppg apart"]
        ev += [f"rule: {t}" for t in ch.favors.get(pid, [])]
        step = f"{ch.label}: start {name(pid)} (bench {name(cout.player.id)})"
        out.append(ProposedAction(
            id=f"{prefix}:j{n}", kind="lineup_swap", league_key=ref.key,
            payload={"slot": str(ch.slot), "slot_label": ch.label, "player_in": pid, "player_in_name": name(pid),
                     "player_out": cout.player.id, "player_out_name": name(cout.player.id),
                     "locks_at": game.kickoff.isoformat() if game else None,
                     "step": step, "principle": principle, "judgment": True},
            rationale=f"Start {name(pid)} at {ch.label} over {name(cout.player.id)}: {rationale} [{principle}]",
            evidence=ev, deadline=game.kickoff if game else None,
        ).model_dump(mode="json"))
    return out


def judge(deps: LineupDeps, ref: LeagueRef, week: int, settings, team, index, cands, result: LineupResult,
          projections: dict) -> tuple[list, dict, dict]:
    """The judgment layer over the optimizer: corrections stay, close calls go to the rules or the LLM."""
    rules = deps.lineup_rules
    name = lambda pid: index.by_id(pid).name if pid and index.by_id(pid) else (pid or "(empty)")
    corrections, close = split_moves(result, cands, rules.judgment_margin)
    choices = choices_from(result, cands, settings.starting_slots, close, rules.judgment_margin)
    opp_proj, opp_name = opponent_context(deps, ref, week, settings, projections)
    mode, edge = matchup_mode(result.projected_after, opp_proj, rules.underdog_margin)
    qb1 = my_qb1(cands)
    for ch in choices:
        annotate(ch, mode, qb1, rules.top_te)

    picks: dict = {}
    advice_line, notes = None, []
    adviser = deps.lineup_adviser
    if choices and adviser is not None and adviser.enabled:
        hurt = {c.player.position for c in cands if c.is_current_starter and not c.available}
        profile = league_profile(ref, settings, team, week, hurt) | {
            "matchup_mode": mode, "my_projected": round(result.projected_after, 2), "opponent_projected": opp_proj,
            "opponent": opp_name, "judgment_margin_ppg": rules.judgment_margin, "underdog_margin": rules.underdog_margin}
        from ffagent.analysis.lineup_rules import slot_labels
        now_at, labels = current_by_index(settings.starting_slots, cands), slot_labels(settings.starting_slots)
        lineup_rows = []
        for i, slot in enumerate(settings.starting_slots):
            pid = result.assignments[i].player_id if i < len(result.assignments) else None
            c = next((x for x in cands if x.player.id == pid), None)
            lineup_rows.append({"slot": labels[i], "currently_starting": name(now_at[i]) if i in now_at else "(empty)"}
                               | (candidate_row(c) if c else {"id": None, "name": "(empty)"}))
        choice_rows = [{"slot": ch.label, "current_id": ch.current_id, "margin_ppg": ch.margin,
                        "projection_pick": candidate_row(ch.chosen, ch.favors.get(ch.chosen.player.id)),
                        "alternative": candidate_row(ch.alternative, ch.favors.get(ch.alternative.player.id))} for ch in choices]
        decisions = deps.store.recent_decisions(ref.key) if deps.store is not None else []
        res = adviser.advise(profile, lineup_rows, choice_rows, decisions)
        if res.error:
            advice_line = f"advise: {res.error[:90]}; rules decide the close calls"
        else:
            advice_line = f"advise: {res.model} decided {len(res.decisions)} of {len(choices)} close calls"
            if res.rejected:
                advice_line += f"; dropped by validation: {'; '.join(res.rejected)}"
            notes = list(res.notes)
            for d in res.decisions:
                picks[d.slot] = (d.start_id, d.principle, d.rationale)
    for ch in choices:
        if ch.label in picks:
            continue
        pid = resolve(ch)
        why = ch.favors.get(pid, [])
        picks[ch.label] = (pid, "; ".join(why) if why else "close call: keep the current starter",
                           f"Start {name(pid)} at {ch.label}" if why else f"Keep {name(pid)} at {ch.label}")

    summary = {"mode": f"{mode} mode" + (f": projected {round(result.projected_after, 1)} vs {opp_name} {opp_proj} ({edge:+.1f})" if edge is not None else " (no opponent projection)"),
               "locks": [f"{c.player.name} (ROS {c.player.position}#{c.player.ros_pos_rank})" for c in cands if c.must_start],
               "close_calls": [choice_line(ch, picks[ch.label][0], name) for ch in choices],
               "advise": advice_line, "notes": notes}
    return corrections, picks, {"choices": choices, "summary": summary}


def build_lineup_graph(deps: LineupDeps, checkpointer: BaseCheckpointSaver | None = None):
    def analyze(state: LineupState) -> dict[str, Any]:
        ref = LeagueRef.model_validate(state["league"])
        week = state["week"]
        now = datetime.fromisoformat(state["now"]).astimezone(UTC)
        if ref.my_team_id is None:
            return {"error": "no team of mine in this league (commissioner view); lineup workflow skipped", "proposals": []}
        settings, team, index, schedule, cands, projections = load_context(deps, ref, week, now)
        rules = deps.lineup_rules
        # Judgment facts: expert ROS ranks (locks), depth charts on other platforms, recent performance.
        enrich(deps, ref, index, [])
        for pid, rank in ros_ranks(deps, ref).items():
            if index.by_id(pid) is not None:
                index.by_id(pid).ros_pos_rank = rank
        recent = recent_performance(deps, ref, index, [], week - 1, settings.scoring)
        for c in cands:
            c.recent = recent.get(c.player.id)
        mark_locks(cands, settings.starting_slots, {Position(k): v for k, v in rules.lock_ranks.items() if k in Position.__members__},
                   rules.lock_max_gap)
        result = optimize_lineup(settings.starting_slots, cands, close_margin=max(deps.close_margin, rules.judgment_margin))
        corrections, picks, judged = judge(deps, ref, week, settings, team, index, cands, result, projections)
        summary = summary_from(result, team, index, schedule) | judged["summary"]
        summary["pending"] = pending_verification(deps, ref, week, team, index)
        summary["sources"] = sources_line(deps)
        prefix = thread_id(ref, week)
        proposals = proposals_from(replace(result, moves=corrections), cands, index, schedule, ref, week, prefix, projections)
        proposals += judgment_proposals(judged["choices"], picks, cands, index, schedule, ref, prefix)
        return {"proposals": proposals, "summary": summary}

    def record(state: LineupState) -> dict[str, Any]:
        if deps.store is not None and state.get("proposals"):
            ref = LeagueRef.model_validate(state["league"])
            deps.store.record_decisions(ref.key, state["week"], "lineup", state["proposals"], state.get("decisions", []),
                                        now=datetime.fromisoformat(state["now"]))
        return {}

    return build_review_graph(analyze, checkpointer, record)
