import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from ffagent.domain.models import LeagueRef, Platform
from ffagent.graphs.lineup import LineupDeps, build_lineup_graph, thread_id
from ffagent.providers.sleeper import SleeperProvider
from ffagent.schedule.nfl import parse_scoreboard
from ffagent.sources.projections import parse_projections
from tests.providers.test_sleeper import FakeClient

FIX = Path(__file__).parent.parent / "fixtures"
NOW = "2026-10-07T18:00:00-06:00"  # Wednesday evening before the week-5 Thursday game


class FakeProjections:
    def __init__(self, data):
        self.data = data

    def week(self, ref, week):
        return self.data


@pytest.fixture
def deps():
    sched = parse_scoreboard(json.loads((FIX / "espn" / "scoreboard_2026_w5.json").read_text()))
    proj = parse_projections(json.loads((FIX / "sleeper" / "projections_w5.json").read_text()))
    return LineupDeps(SleeperProvider(FakeClient()), FakeProjections(proj), lambda s, w: sched)


@pytest.fixture
def ref():
    return LeagueRef(platform=Platform.SLEEPER, league_id="1000000000000000001", season=2026,
                     my_team_id="1", name="Test League")


def run(graph, ref, week=5):
    cfg = {"configurable": {"thread_id": thread_id(ref, week)}}
    out = graph.invoke({"league": ref.model_dump(mode="json"), "week": week, "now": NOW}, cfg)
    return out, cfg


def test_interrupts_with_proposals(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    out, _ = run(graph, ref)
    assert "__interrupt__" in out
    payload = out["__interrupt__"][0].value
    assert payload["league"]["league_id"] == ref.league_id
    assert payload["summary"]["projected_after"] >= payload["summary"]["projected_before"]
    assert payload["proposals"], "fixture roster is deliberately suboptimal"
    p = payload["proposals"][0]
    assert p["kind"] == "lineup_swap" and p["payload"]["player_in_name"] and p["evidence"]
    assert " vs " in p["evidence"][0] and "None" not in p["evidence"][0]


def test_approve_builds_checklist(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    out, cfg = run(graph, ref)
    props = out["__interrupt__"][0].value["proposals"]
    decisions = [{"action_id": p["id"], "verdict": "approved"} for p in props]
    final = graph.invoke(Command(resume=decisions), cfg)
    assert len(final["checklist"]) == len(props)
    assert final["checklist"][0].startswith(props[0]["payload"]["slot"] + ": start ")


def test_reject_leaves_checklist_empty_and_records_decision(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    out, cfg = run(graph, ref)
    props = out["__interrupt__"][0].value["proposals"]
    decisions = [{"action_id": p["id"], "verdict": "rejected", "note": "riding the hot hand"} for p in props]
    final = graph.invoke(Command(resume=decisions), cfg)
    assert final["checklist"] == []
    assert final["decisions"][0]["note"] == "riding the hot hand"


def test_missing_decision_is_an_error(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    _, cfg = run(graph, ref)
    with pytest.raises(ValueError):
        graph.invoke(Command(resume=[]), cfg)


def test_rerun_of_a_finished_thread_does_not_ask_again(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    out, cfg = run(graph, ref)
    props = out["__interrupt__"][0].value["proposals"]
    graph.invoke(Command(resume=[{"action_id": p["id"], "verdict": "approved"} for p in props]), cfg)
    state = graph.get_state(cfg)
    assert state.next == ()  # finished; the CLI checks this before invoking again
    assert state.values["checklist"]


def test_no_team_in_league_is_reported_not_raised(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    ref.my_team_id = None
    out, _ = run(graph, ref)
    assert "no team of mine" in out["error"] and "__interrupt__" not in out


def test_already_optimal_lineup_does_not_interrupt(deps, ref, monkeypatch):
    from ffagent.analysis import lineup as mod
    real = mod.optimize_lineup

    def no_moves(slots, cands, close_margin=1.0):
        r = real(slots, cands, close_margin)
        r.moves = []
        return r
    monkeypatch.setattr("ffagent.graphs.lineup.optimize_lineup", no_moves)
    graph = build_lineup_graph(deps, MemorySaver())
    out, _ = run(graph, ref)
    assert "__interrupt__" not in out and out["checklist"] == [] and out["proposals"] == []


def test_locked_players_are_not_proposed(deps, ref):
    graph = build_lineup_graph(deps, MemorySaver())
    cfg = {"configurable": {"thread_id": "lineup:late"}}
    late = "2026-10-12T20:00:00-06:00"  # Monday evening: every game but MNF has kicked off
    out = graph.invoke({"league": ref.model_dump(mode="json"), "week": 5, "now": late}, cfg)
    props = out.get("__interrupt__", [None])[0]
    if props is not None:
        for p in props.value["proposals"]:
            assert p["payload"]["locks_at"] > late


class FakeExpert:
    """ros_ranks only: the values gateway's expert, enough to make a player a lock."""

    def __init__(self, ranks):
        self.ranks = ranks

    def ros_ranks(self, ref):
        return self.ranks


class FakeValues:
    def __init__(self, expert):
        self.expert = expert


class FakeLineupLLM:
    def __init__(self, out):
        self.out, self.messages = out, None

    def invoke(self, messages):
        self.messages = messages
        return self.out


def _props(out):
    return out["__interrupt__"][0].value["proposals"]


def test_close_calls_are_choices_not_corrections_without_the_llm(deps, ref):
    out, _ = run(build_lineup_graph(deps, MemorySaver()), ref)
    payload = out["__interrupt__"][0].value
    names = {(p["payload"]["player_in_name"], p["payload"]["player_out_name"]) for p in _props(out)}
    assert names == {("Bijan Robinson", "Christian McCaffrey"), ("Amon-Ra St. Brown", "Justin Jefferson")}  # > 2 ppg each
    s = payload["summary"]
    assert s["mode"].startswith("floor mode") and s["advise"] is None and s["locks"] == []
    assert any(c.startswith("Jonathan Taylor over Christian McCaffrey at RB") and c.endswith("keep Jonathan Taylor") for c in s["close_calls"])


def test_lock_forces_a_star_in_and_says_so(deps, ref):
    from ffagent.domain.identity import PlayerIndex
    idx = PlayerIndex(deps.provider.players())
    cmc = next(p for p in idx if p.name == "Christian McCaffrey")
    deps.values = FakeValues(FakeExpert({cmc.id: 2}))  # ROS RB#2: a lock; Bijan is 6.4 ahead but takes the other RB spot
    out, _ = run(build_lineup_graph(deps, MemorySaver()), ref)
    payload = out["__interrupt__"][0].value
    assert payload["summary"]["locks"] == ["Christian McCaffrey (ROS RB#2)"]
    ins = {p["payload"]["player_in_name"] for p in _props(out)}
    outs = {p["payload"]["player_out_name"] for p in _props(out)}
    assert "Christian McCaffrey" not in outs and "Bijan Robinson" in ins
    assert not any(c.startswith("Jonathan Taylor over Christian McCaffrey") for c in payload["summary"]["close_calls"])


def test_llm_decides_a_close_call_against_the_projection(deps, ref):
    from ffagent.domain.identity import PlayerIndex
    from ffagent.llm.advise import LineupAdvice, LineupAdviceOut, LineupAdviser
    idx = PlayerIndex(deps.provider.players())
    cmc = next(p for p in idx if p.name == "Christian McCaffrey").id
    llm = FakeLineupLLM(LineupAdviceOut(decisions=[LineupAdvice(slot="RB1", start_id=cmc, principle="I ride my hot hand",
                                                                 rationale="McCaffrey has the role this week")],
                                        notes=["Taylor is a late-slate game"]))
    deps.lineup_adviser = LineupAdviser(llm, "fake-model", playbook="- I ride my hot hand")
    out, cfg = run(build_lineup_graph(deps, MemorySaver()), ref)
    payload = out["__interrupt__"][0].value
    judged = [p for p in _props(out) if p["payload"].get("judgment")]
    assert len(judged) == 1 and judged[0]["payload"]["slot"] == "RB" and judged[0]["payload"]["slot_label"] == "RB1"
    assert judged[0]["payload"]["player_in_name"] == "Christian McCaffrey"
    assert judged[0]["payload"]["player_out_name"] == "Jonathan Taylor" and judged[0]["rationale"].endswith("[I ride my hot hand]")
    assert judged[0]["rationale"].startswith("Start Christian McCaffrey at RB1 over Jonathan Taylor: ")
    assert "close call: 1.8 ppg apart" in judged[0]["evidence"]
    s = payload["summary"]
    assert s["advise"] == "advise: fake-model decided 1 of 2 close calls" and s["notes"] == ["Taylor is a late-slate game"]
    system, human = llm.messages
    assert "I ride my hot hand" in system[1] and '"close_calls"' in human[1] and '"matchup_mode": "floor"' in human[1]
    assert '"currently_starting": "Christian McCaffrey"' in human[1]  # the optimizer's lineup is labelled against the real one
    # approving it puts the swap on the checklist like any other move
    graph = build_lineup_graph(deps, MemorySaver())
    out, cfg = run(graph, ref)
    final = graph.invoke(Command(resume=[{"action_id": p["id"], "verdict": "approved"} for p in _props(out)]), cfg)
    assert "RB1: start Christian McCaffrey (bench Jonathan Taylor)" in final["checklist"]


def test_llm_failure_falls_back_to_the_rules(deps, ref):
    from ffagent.llm.advise import LineupAdviser

    class Boom:
        def invoke(self, messages):
            raise RuntimeError("rate limited")
    deps.lineup_adviser = LineupAdviser(Boom(), "m")
    out, _ = run(build_lineup_graph(deps, MemorySaver()), ref)
    s = out["__interrupt__"][0].value["summary"]
    assert s["advise"].startswith("advise: RuntimeError: rate limited; rules decide")
    assert not any(p["payload"].get("judgment") for p in _props(out))


def test_qb1_is_the_best_ranked_qb_not_whoever_is_in_the_slot(deps, ref):
    from ffagent.analysis.lineup import Candidate
    from ffagent.domain.identity import PlayerIndex
    from ffagent.domain.models import Slot
    from ffagent.graphs.lineup import my_qb1
    idx = PlayerIndex(deps.provider.players())
    allen = next(p for p in idx if p.name == "Josh Allen")
    mahomes = next(p for p in idx if p.name == "Patrick Mahomes")
    cands = [Candidate(player=mahomes, points=18.0, current_slot=Slot.QB), Candidate(player=allen, points=17.0, current_slot=Slot.BN)]
    assert my_qb1(cands) == mahomes.id          # no ranks: the slot decides
    allen.ros_pos_rank, mahomes.ros_pos_rank = 2, 9
    assert my_qb1(cands) == allen.id            # ranks: the established QB1, even from the bench
