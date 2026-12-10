"""Command line entry point. v1 is run manually: `ffagent leagues`, later `ffagent run <workflow>`."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC
from pathlib import Path

from ffagent.config import Config, load_config
from ffagent.domain.identity import PlayerIndex
from ffagent.domain.models import LeagueRef, Platform
from ffagent.providers.base import AuthExpired


def build_providers(config: Config) -> dict[str, object]:
    """Real providers, keyed by platform. Tests swap this out."""
    from ffagent.providers.sleeper import SleeperClient, SleeperProvider

    providers: dict[str, object] = {}
    platforms = {lc.platform for lc in config.leagues}
    if Platform.SLEEPER in platforms:
        providers["sleeper"] = SleeperProvider(SleeperClient())
    if Platform.ESPN in platforms:
        from ffagent.providers.espn import ESPNProvider
        providers["espn"] = ESPNProvider.from_env(config.season)
    return providers


def resolve_refs(config: Config, providers: dict[str, object]) -> list[LeagueRef]:
    refs = []
    for lc in config.leagues:
        ref = lc.to_ref(config.season)
        p = providers[lc.platform]
        if ref.my_team_id is None and lc.me:
            ref.my_team_id = p.find_my_team(ref, lc.me)
        if not ref.name:
            ref.name = p.league_name(ref)
        refs.append(ref)
    return refs


def _entry(index: PlayerIndex, e) -> dict:
    pl = index.by_id(e.player_id) if e.player_id else None
    return {"slot": e.slot, "player_id": e.player_id,
            "name": pl.name if pl else ("(empty)" if e.is_empty else e.player_id),
            "pos": pl.position if pl else None, "team": pl.team if pl else None,
            "injury": pl.injury_status if pl else None}


def cmd_leagues(config: Config, args) -> int:
    providers = build_providers(config)
    out = []
    for ref in resolve_refs(config, providers):
        p = providers[ref.platform]
        try:
            settings, teams = p.settings(ref), p.teams(ref)
        except AuthExpired as e:
            print(f"{ref.name or ref.key}: {e}", file=sys.stderr)
            continue
        index = PlayerIndex(p.players())
        teams_out = []
        for t in teams:
            teams_out.append({"id": t.id, "name": t.name, "owner": t.owner, "record": f"{t.wins}-{t.losses}",
                              "faab_remaining": t.faab_remaining, "waiver_priority": t.waiver_priority,
                              "mine": t.id == ref.my_team_id,
                              "starters": [_entry(index, e) for e in t.starters],
                              "bench": [_entry(index, e) for e in t.roster if not e.is_starter]})
        out.append({"league": ref.model_dump(mode="json"),
                    "settings": settings.model_dump(mode="json"), "teams": teams_out})

    if args.json:
        print(json.dumps(out, indent=1, default=str))
        return 0
    for lg in out:
        role = "" if lg["league"]["my_team_id"] else " — no team of mine here (commissioner view)"
        print(f"\n== {lg['league']['name']} ({lg['league']['platform']} {lg['league']['league_id']}) "
              f"{lg['settings']['num_teams']} teams, {lg['settings']['waiver_type']} waivers{role}")
        for t in lg["teams"]:
            marker = "*" if t["mine"] else " "
            budget = f"FAAB {t['faab_remaining']}" if t["faab_remaining"] is not None else f"priority {t['waiver_priority']}"
            print(f"{marker} {t['name']} ({t['owner']}) {t['record']} {budget}")
            if t["mine"] or args.all:
                for e in t["starters"]:
                    inj = f" [{e['injury']}]" if e["injury"] not in (None, "healthy") else ""
                    print(f"    {e['slot']:<10} {e['name']} {e['pos'] or ''} {e['team'] or ''}{inj}")
                for e in t["bench"]:
                    inj = f" [{e['injury']}]" if e["injury"] not in (None, "healthy") else ""
                    print(f"    {e['slot']:<10} {e['name']} {e['pos'] or ''} {e['team'] or ''}{inj}")
    return 0


def build_adviser(config: Config, playbook_name: str, cls=None):
    """The LLM advise node for one playbook (waivers by default), or a disabled one when turned off or unconfigured."""
    from ffagent.llm.advise import Adviser, load_playbook

    cls = cls or Adviser
    if not config.llm.enabled or os.environ.get("FFAGENT_NO_LLM"):
        return cls(None)
    playbook = load_playbook(config.playbook_dir, playbook_name)
    try:
        return cls.from_config(config.llm.model, playbook, config.llm.temperature)
    except Exception as e:  # noqa: BLE001 - missing key or provider package: run without the node
        print(f"advise node off ({type(e).__name__}: {str(e)[:80]})", file=sys.stderr)
        return cls(None)


def build_lineup_deps(config: Config, providers: dict[str, object], store=None):
    """Real projections + schedule for the graphs. Tests swap this out."""
    from ffagent.graphs.lineup import LineupDeps
    from ffagent.providers.espn import ESPNProjections
    from ffagent.providers.sleeper import SleeperClient, SleeperProvider
    from ffagent.schedule.nfl import fetch_week
    from ffagent.sources.fantasy_api_source import (
        FantasyAPISource,
        FantasyAPISourceClient,
        api_key_from_env,
    )
    from ffagent.sources.gateway import ProjectionGateway
    from ffagent.sources.projections import SleeperProjections
    from ffagent.sources.trending import SleeperTrends
    from ffagent.sources.values import ValueGateway

    key = api_key_from_env()
    from ffagent.sources.fantasy_api_source import base_url_from_env
    fp = (FantasyAPISourceClient(key, cache_dir=config.data_dir / "cache", cache_hours=config.expert_cache_hours)
          if key and base_url_from_env() else None)
    # Sleeper's trending feed is the pickup-trend signal for every league; it needs no credentials.
    from ffagent.sources.stats import SleeperStats

    nfl = providers.get("sleeper") or SleeperProvider(SleeperClient())
    trends = SleeperTrends(nfl)
    stats = SleeperStats()
    from ffagent.llm.advise import LineupAdviser

    adviser = build_adviser(config, "waivers")
    lineup_adviser = build_adviser(config, "lineup", LineupAdviser)
    deps = {}
    for plat, p in providers.items():
        default = ESPNProjections(p) if plat == "espn" else SleeperProjections()
        expert = FantasyAPISource(fp, lambda ref, p=p: PlayerIndex(p.players())) if fp else None
        default_name = "ESPN" if plat == "espn" else "Sleeper"
        gateway = ProjectionGateway(default, expert, default_name=default_name)
        values = ValueGateway(default, expert, default_name=default_name)
        deps[plat] = LineupDeps(p, gateway, fetch_week, store=store, values=values, trends=trends, nfl=nfl,
                                stats=stats, adviser=adviser, lineup_adviser=lineup_adviser, lineup_rules=config.lineup)
    return deps


def _select_refs(config: Config, providers, league: str | None) -> list[LeagueRef] | None:
    refs = resolve_refs(config, providers)
    if league:
        refs = [r for r in refs if league.lower() in (r.name.lower(), r.league_id)]
        if not refs:
            print(f"no league matches {league!r}", file=sys.stderr)
            return None
    return refs


def _week_for(deps, ref, override: int | None) -> int:
    deps.provider.league_name(ref)  # ensures the league is loaded (ESPN reads the week from it)
    return override or deps.provider.current_week()


def _now():
    from datetime import datetime
    return datetime.now(UTC)


def _sleep(seconds: float) -> None:
    import time
    time.sleep(seconds)


def cmd_run_lineup(config: Config, args) -> int:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    from ffagent.graphs.lineup import build_lineup_graph, thread_id
    from ffagent.review.cli import collect_decisions, print_checklist, print_review
    from ffagent.store.db import Store

    providers = build_providers(config)
    tz = ZoneInfo(config.timezone)
    store = None if args.dry_run else Store(config.data_dir / "ffagent.sqlite")
    deps_by_platform = build_lineup_deps(config, providers, store)
    refs = _select_refs(config, providers, args.league)
    if refs is None:
        return 2
    now = datetime.fromisoformat(args.now) if args.now else _now()
    saver = MemorySaver() if args.dry_run else store.checkpointer()

    for ref in refs:
        deps = deps_by_platform[ref.platform]
        week = _week_for(deps, ref, args.week)
        graph = build_lineup_graph(deps, saver)
        cfg = {"configurable": {"thread_id": thread_id(ref, week)}}
        prior = graph.get_state(cfg)
        if prior.values and not prior.next and not args.again:
            print(f"\n== {ref.name}: already reviewed for week {week}; use --again to redo")
            print_checklist(ref.name, prior.values.get("checklist", []))
            continue
        if prior.next:
            out = {"__interrupt__": prior.tasks[0].interrupts} if prior.tasks and prior.tasks[0].interrupts else None
        else:
            out = None
        if out is None:
            try:
                out = graph.invoke({"league": ref.model_dump(mode="json"), "week": week, "now": now.isoformat()}, cfg)
            except AuthExpired as e:
                print(f"{ref.name}: {e}", file=sys.stderr)
                continue
        if out.get("error"):
            print(f"\n== {ref.name}: {out['error']}")
            continue
        if "__interrupt__" not in out:
            s = out["summary"]
            print(f"\n== {ref.name} — week {week} — {s['team']}: lineup already optimal ({s['projected_after']} projected)")
            if s.get("sources"):
                print(f"   {s['sources']}")
            if s.get("mode"):
                print(f"   {s['mode']}")
            for f in s.get("flags", []):
                print(f"   ? {f}")
            for c in s.get("close_calls", []):
                print(f"   ~ close call: {c}")
            for n in s.get("notes", []):
                print(f"   📝 {n}")
            for line in s.get("pending", []):
                print(f"   ! still to do from an earlier review: {line}")
            continue
        payload = out["__interrupt__"][0].value
        print_review(payload, tz=tz)
        if args.dry_run:
            continue
        decisions = collect_decisions(payload["proposals"], auto_approve=args.auto_approve)
        final = graph.invoke(Command(resume=decisions), cfg)
        print_checklist(ref.name, final.get("checklist", []))
    return 0


def cmd_run_waivers(config: Config, args) -> int:
    from datetime import datetime

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    from ffagent.graphs.waivers import build_waiver_graph, target_week, thread_id
    from ffagent.review.cli import collect_decisions, print_checklist
    from ffagent.store.db import Store

    providers = build_providers(config)
    store = None if args.dry_run else Store(config.data_dir / "ffagent.sqlite")
    deps_by_platform = build_lineup_deps(config, providers, store)
    refs = _select_refs(config, providers, args.league)
    if refs is None:
        return 2
    now = datetime.fromisoformat(args.now) if args.now else _now()
    saver = MemorySaver() if args.dry_run else store.checkpointer()

    for ref in refs:
        deps = deps_by_platform[ref.platform]
        week = _week_for(deps, ref, args.week)
        wk = target_week(deps.schedule_for_week, ref.season, week, now)
        graph = build_waiver_graph(deps, saver, max_claims=config.waivers.max_claims, stream_defense=config.waivers.stream_defense)
        cfg = {"configurable": {"thread_id": thread_id(ref, wk)}}
        prior = graph.get_state(cfg)
        if prior.values and not prior.next and not args.again:
            print(f"\n== {ref.name}: waivers already reviewed for week {wk}; use --again to redo")
            print_checklist(ref.name, prior.values.get("checklist", []))
            continue
        try:
            out = graph.invoke({"league": ref.model_dump(mode="json"), "week": week, "now": now.isoformat()}, cfg) \
                if not prior.next else {"__interrupt__": prior.tasks[0].interrupts, "summary": prior.values.get("summary", {})}
        except AuthExpired as e:
            print(f"{ref.name}: {e}", file=sys.stderr)
            continue
        if out.get("error"):
            print(f"\n== {ref.name}: {out['error']}")
            continue
        s = out["summary"]
        how = f"FAAB {s['budget']} left" if s.get("budget") is not None else f"waiver priority {s.get('priority')}"
        print(f"\n== {ref.name} — waivers for week {s['week']} — {s['team']} — {how}")
        print(f"   {s['values']}")
        if s.get("pending"):
            print(f"   pending claims: {', '.join(s['pending'])}")
        for v in s.get("verify", []):
            print(f"   ✓ last review: {v}")
        if s.get("stream"):
            print(f"   {s['stream']}")
        if s.get("advise"):
            print(f"   {s['advise']}")
        for w in s.get("watch", []):
            print(f"   👀 {w}")
        for q in s.get("holds_questioned", []):
            print(f"   ❓ hold questioned: {q}")
        if s.get("hurt_positions"):
            print(f"   my injured starters at: {', '.join(s['hurt_positions'])} (depth there counts 1.5x)")
        for h in s.get("holds", []):
            print(f"   ⛔ hold: {h}")
        if s.get("drop_candidates"):
            print(f"   cheapest drops: {', '.join(s['drop_candidates'])}")
        for line in s.get("trending", []):
            print(f"   ↑ trending: {line}")
        for line in s.get("trending_drops", []):
            print(f"   ↓ on my roster, being dropped: {line}")
        if "__interrupt__" not in out:
            print("   no pickup worth a claim")
            continue
        payload = out["__interrupt__"][0].value
        for n, p in enumerate(payload["proposals"], 1):
            print(f"\n   [{n}] {p['rationale']}")
            for e in p["evidence"]:
                print(f"       - {e}")
            print(f"       → {p['payload']['step']}")
        if args.dry_run:
            continue
        decisions = collect_decisions(payload["proposals"], auto_approve=args.auto_approve)
        final = graph.invoke(Command(resume=decisions), cfg)
        print_checklist(ref.name, final.get("checklist", []))
    return 0


def cmd_run_trades(config: Config, args) -> int:
    from datetime import datetime

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    from ffagent.graphs.trades import build_trade_graph, thread_id
    from ffagent.graphs.waivers import target_week
    from ffagent.llm.advise import TradeAdviser, load_playbook
    from ffagent.review.cli import collect_decisions, print_checklist
    from ffagent.store.db import Store

    providers = build_providers(config)
    store = None if args.dry_run else Store(config.data_dir / "ffagent.sqlite")
    deps_by_platform = build_lineup_deps(config, providers, store)
    refs = _select_refs(config, providers, args.league)
    if refs is None:
        return 2
    now = datetime.fromisoformat(args.now) if args.now else _now()
    saver = MemorySaver() if args.dry_run else store.checkpointer()
    adviser = TradeAdviser(None)
    if config.llm.enabled and not os.environ.get("FFAGENT_NO_LLM"):
        try:
            adviser = TradeAdviser.from_config(config.llm.model, load_playbook(config.playbook_dir, "trades"), config.llm.temperature)
        except Exception as e:  # noqa: BLE001
            print(f"advise node off ({type(e).__name__}: {str(e)[:80]})", file=sys.stderr)

    for ref in refs:
        deps = deps_by_platform[ref.platform]
        week = _week_for(deps, ref, args.week)
        wk = target_week(deps.schedule_for_week, ref.season, week, now)
        graph = build_trade_graph(deps, saver, max_offers=config.trades.max_offers, two_for_one=config.trades.two_for_one, adviser=adviser)
        cfg = {"configurable": {"thread_id": thread_id(ref, wk)}}
        prior = graph.get_state(cfg)
        if prior.values and not prior.next and not args.again:
            print(f"\n== {ref.name}: trades already reviewed for week {wk}; use --again to redo")
            print_checklist(ref.name, prior.values.get("checklist", []))
            continue
        try:
            out = graph.invoke({"league": ref.model_dump(mode="json"), "week": week, "now": now.isoformat()}, cfg) \
                if not prior.next else {"__interrupt__": prior.tasks[0].interrupts, "summary": prior.values.get("summary", {})}
        except AuthExpired as e:
            print(f"{ref.name}: {e}", file=sys.stderr)
            continue
        if out.get("error"):
            print(f"\n== {ref.name}: {out['error']}")
            continue
        s = out["summary"]
        print(f"\n== {ref.name} — trade targets for week {s['week']} — {s['team']} — deadline {s['deadline']}")
        print(f"   {s['values']}")
        print(f"   my starters vs league: {' | '.join(s['strengths'])}")
        for line in s.get("partners", []):
            print(f"   partner: {line}")
        for v in s.get("verify", []):
            print(f"   ✓ last review: {v}")
        if s.get("advise"):
            print(f"   {s['advise']}")
        for w in s.get("watch", []):
            print(f"   👀 {w}")
        if "__interrupt__" not in out:
            print(f"   no offer that helps me without hurting them ({s.get('offers_found', 0)} considered)")
            continue
        payload = out["__interrupt__"][0].value
        for n, p in enumerate(payload["proposals"], 1):
            print(f"\n   [{n}] {p['rationale']}")
            for e in p["evidence"]:
                print(f"       - {e}")
            print(f"       → {p['payload']['step']}")
        if args.dry_run:
            continue
        decisions = collect_decisions(payload["proposals"], auto_approve=args.auto_approve)
        final = graph.invoke(Command(resume=decisions), cfg)
        print_checklist(ref.name, final.get("checklist", []))
    return 0


def cmd_run_audit(config: Config, args) -> int:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    from ffagent.graphs.audit import build_audit_graph, thread_id
    from ffagent.review.cli import collect_decisions, localize, print_checklist
    from ffagent.store.db import Store

    providers = build_providers(config)
    tz = ZoneInfo(config.timezone)
    store = None if args.dry_run else Store(config.data_dir / "ffagent.sqlite")
    deps_by_platform = build_lineup_deps(config, providers, store)
    refs = _select_refs(config, providers, args.league)
    if refs is None:
        return 2
    now = datetime.fromisoformat(args.now) if args.now else _now()
    saver = MemorySaver() if args.dry_run else store.checkpointer()

    for ref in refs:
        deps = deps_by_platform[ref.platform]
        week = _week_for(deps, ref, args.week)
        graph = build_audit_graph(deps, saver, include_me=args.include_me)
        cfg = {"configurable": {"thread_id": thread_id(ref, week, now)}}
        try:
            out = graph.invoke({"league": ref.model_dump(mode="json"), "week": week, "now": now.isoformat()}, cfg)
        except AuthExpired as e:
            print(f"{ref.name}: {e}", file=sys.stderr)
            continue
        if out.get("error"):
            print(f"\n== {ref.name}: {out['error']}")
            continue
        s = out["summary"]
        print(f"\n== {ref.name} — lineup audit week {s['week']} — {s['teams_checked']} teams checked — {now.astimezone(tz).strftime('%a %H:%M %Z')}")
        for line in s.get("report", []):
            print(f"   • {localize(line, tz)}")
        if not s.get("report"):
            print("   every lineup is clean")
        if "__interrupt__" not in out:
            if s.get("report"):
                print("   nothing new to send" + (f" ({s['locked_only']} teams only have locked problems)" if s.get("locked_only") else ""))
            continue
        payload = out["__interrupt__"][0].value
        for n, p in enumerate(payload["proposals"], 1):
            print(f"\n   [{n}] {p['rationale']}")
            for e in p["evidence"]:
                print(f"       - {e}")
            print(f"       → {p['payload']['step']}")
        if args.dry_run:
            continue
        decisions = collect_decisions(payload["proposals"], auto_approve=args.auto_approve)
        final = graph.invoke(Command(resume=decisions), cfg)
        print_checklist(ref.name, final.get("checklist", []))
    return 0


def cmd_run_injury(config: Config, args) -> int:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command

    from ffagent.graphs.injury import build_injury_graph, thread_id
    from ffagent.review.cli import collect_decisions, localize, print_checklist, print_review
    from ffagent.store.db import Store

    providers = build_providers(config)
    tz = ZoneInfo(config.timezone)
    store = None if args.dry_run else Store(config.data_dir / "ffagent.sqlite")
    deps_by_platform = build_lineup_deps(config, providers, store)
    refs = _select_refs(config, providers, args.league)
    if refs is None:
        return 2
    saver = MemorySaver() if args.dry_run else store.checkpointer()

    def one_pass(now: datetime) -> datetime | None:
        """Run every league once; return the last kickoff still ahead today (for --watch), else None."""
        last_ahead = None
        for ref in refs:
            deps = deps_by_platform[ref.platform]
            if hasattr(deps.provider, "refresh"):
                deps.provider.refresh()  # injuries change by the minute on game day
            week = _week_for(deps, ref, args.week)
            graph = build_injury_graph(deps, saver)
            cfg = {"configurable": {"thread_id": thread_id(ref, week, now)}}
            try:
                out = graph.invoke({"league": ref.model_dump(mode="json"), "week": week, "now": now.isoformat()}, cfg)
            except AuthExpired as e:
                print(f"{ref.name}: {e}", file=sys.stderr)
                continue
            if out.get("error"):
                print(f"\n== {ref.name}: {out['error']}")
                continue
            s = out["summary"]
            sched = deps.schedule_for_week(ref.season, week)
            ahead = [g.kickoff for g in sched.games
                     if g.kickoff > now and g.kickoff.astimezone(now.tzinfo).date() == now.date()]
            if ahead:
                last_ahead = max(last_ahead or max(ahead), max(ahead))
            quiet = "__interrupt__" not in out
            header = f"\n== {ref.name} — week {week} — {s['team']} — {now.astimezone(tz).strftime('%a %H:%M %Z')}"
            if quiet:
                print(header + ": no injury moves needed")
            if s.get("sources"):
                print(f"   {s['sources']}")
            for line in s.get("pending", []):
                print(f"   ! still to do from the lineup review: {line}")
            for c in s.get("changes", []):
                print(f"   Δ {c}")
            for w in s.get("warnings", []):
                print(f"   ! {w}")
            for w in s.get("watch", []):
                print(f"   ? watch: {localize(w, tz)}")
            if quiet:
                continue
            payload = out["__interrupt__"][0].value
            print_review(payload, tz=tz)
            if args.dry_run:
                continue
            decisions = collect_decisions(payload["proposals"], auto_approve=args.auto_approve)
            final = graph.invoke(Command(resume=decisions), cfg)
            print_checklist(ref.name, final.get("checklist", []))
        return last_ahead

    now = datetime.fromisoformat(args.now) if args.now else _now()
    last = one_pass(now)
    if not args.watch:
        return 0
    interval = timedelta(minutes=args.interval)
    while last is not None and now < last + timedelta(minutes=5):
        _sleep(interval.total_seconds())
        now = (now + interval) if args.now else _now()
        last = one_pass(now) or last
    print("\nwatch finished: no more kickoffs today")
    return 0


def cmd_secrets(config: Config, args) -> int:
    from ffagent.secrets import KNOWN, Secrets

    s = Secrets.from_env()
    chain = ",".join(b.name for b in s.backends)
    if args.action == "set":
        import getpass
        value = getpass.getpass(f"{args.name}: ").strip() if args.value is None else args.value
        if not value:
            print("nothing set (empty value)", file=sys.stderr)
            return 2
        try:
            where = s.set(args.name, value)
        except RuntimeError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"{args.name} stored in {where}")
        return 0
    # check
    print(f"secrets backends: {chain}")
    missing = []
    for f in s.check(KNOWN):
        mark = f"found in {f.backend}" if f.backend else "missing"
        print(f"  {f.key:<36} {mark:<18} {KNOWN[f.key]}")
        if not f.backend:
            missing.append(f.key)
    for b in s.backends:
        if getattr(b, "last_error", None):
            print(f"  ! {b.name}: last error {b.last_error} (credentials/permissions?)")
    if args.probe and s.get("ESPN_S2") and s.get("ESPN_SWID"):
        from ffagent.providers.base import AuthExpired
        from ffagent.providers.espn_client import ESPNClient
        espn = [lc for lc in config.leagues if lc.platform == "espn"]
        if espn:
            try:
                ESPNClient.from_env(config.season).league(espn[0].league_id, ["mStatus"])
                print("  ESPN cookies: valid")
            except AuthExpired:
                print("  ! ESPN cookies: rejected (expired?) — refresh ESPN_S2 and ESPN_SWID")
            except Exception as e:  # noqa: BLE001
                print(f"  ? ESPN probe failed: {type(e).__name__}")
    return 0


def cmd_demo(args) -> int:
    """Run every workflow on recorded fixtures with a fixed clock. No credentials, no network."""
    import argparse as _ap
    import tempfile

    from ffagent.demo import CLOCKS, build_demo_deps, build_demo_providers, demo_config

    global build_providers, build_lineup_deps  # the run commands look these up at call time
    data_dir = Path(tempfile.mkdtemp(prefix="ffagent-demo-"))
    config = demo_config(data_dir)
    build_providers = lambda config: build_demo_providers()
    build_lineup_deps = lambda config, providers, store=None: build_demo_deps(config, providers, store)
    workflows = ["lineup", "injury", "waivers", "trades", "audit"] if args.workflow == "all" else [args.workflow]
    print("ffagent demo: recorded fixtures, fixed clock, no credentials. Leagues: a synthetic Sleeper league on a real "
          "player database and a scrubbed ESPN league. Proposals are auto-approved unless --interactive.\n")
    runners = {"lineup": cmd_run_lineup, "injury": cmd_run_injury, "waivers": cmd_run_waivers,
               "trades": cmd_run_trades, "audit": cmd_run_audit}
    for wf in workflows:
        print(f"\n{'=' * 78}\n  {wf.upper()}  (clock {CLOCKS[wf]})\n{'=' * 78}")
        ns = _ap.Namespace(league=None, week=None, now=CLOCKS[wf], dry_run=False, auto_approve=not args.interactive,
                           again=True, watch=False, interval=15, no_llm=args.no_llm, include_me=False)
        rc = runners[wf](config, ns)
        if rc:
            return rc
    print(f"\ndemo state written under {data_dir} (safe to delete)")
    return 0


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv
    load_dotenv()  # .env is one backend; keyring and SSM are the others (FFAGENT_SECRETS)
    from ffagent import secrets as _secrets
    _secrets.secrets().export()  # LLM provider SDKs only read the environment
    ap = argparse.ArgumentParser(prog="ffagent")
    ap.add_argument("--config", default="ffagent.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("leagues", help="print normalized leagues and rosters")
    lg.add_argument("--json", action="store_true")
    lg.add_argument("--all", action="store_true", help="show every team's roster, not just mine")
    run = sub.add_parser("run", help="run a workflow now")
    run.add_argument("workflow", choices=["lineup", "injury", "waivers", "trades", "audit"])
    run.add_argument("--league", help="league name or id; default all")
    run.add_argument("--week", type=int)
    run.add_argument("--now", help="ISO timestamp override (testing)")
    run.add_argument("--dry-run", action="store_true", help="show proposals, do not ask or record")
    run.add_argument("--auto-approve", action="store_true")
    run.add_argument("--again", action="store_true", help="redo a league already reviewed this week")
    run.add_argument("--watch", action="store_true", help="injury: keep checking until the day's last kickoff")
    run.add_argument("--interval", type=int, default=15, help="injury --watch: minutes between checks")
    run.add_argument("--no-llm", action="store_true", help="skip the advise node; deterministic proposals only")
    run.add_argument("--include-me", action="store_true", help="audit: include my own team")
    demo = sub.add_parser("demo", help="run every workflow on recorded fixtures; no credentials needed")
    demo.add_argument("--workflow", choices=["all", "lineup", "injury", "waivers", "trades", "audit"], default="all")
    demo.add_argument("--interactive", action="store_true", help="prompt for each proposal instead of auto-approving")
    demo.add_argument("--no-llm", action="store_true", help="deterministic rules only")
    sec = sub.add_parser("secrets", help="where credentials live; set or check them")
    sec.add_argument("action", choices=["set", "check"])
    sec.add_argument("name", nargs="?", help="secret name for `set`, e.g. ESPN_S2")
    sec.add_argument("--value", help="value for `set` (prompted without echo if omitted)")
    sec.add_argument("--probe", action="store_true", help="check: also test the ESPN cookies against a league")
    args = ap.parse_args(argv)

    if getattr(args, "no_llm", False):
        os.environ["FFAGENT_NO_LLM"] = "1"
    if args.cmd == "demo":
        return cmd_demo(args)
    if os.environ.get("FFAGENT_BUNDLE"):   # cloud hosts: config and playbooks come from S3, next to --config
        from ffagent import bundle
        try:
            got = bundle.sync_from_env(Path(args.config).parent)
            print(f"bundle: {len(got or [])} files from {os.environ['FFAGENT_BUNDLE']}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 - no bundle means no config: say why and stop
            print(f"bundle: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            return 2
    try:
        config = load_config(args.config)
    except FileNotFoundError:
        print(f"config not found: {args.config}", file=sys.stderr)
        return 2
    if args.cmd == "secrets":
        if args.action == "set" and not args.name:
            print("secrets set needs a name", file=sys.stderr)
            return 2
        return cmd_secrets(config, args)
    if args.cmd == "leagues":
        return cmd_leagues(config, args)
    if args.cmd == "run" and args.workflow == "lineup":
        return cmd_run_lineup(config, args)
    if args.cmd == "run" and args.workflow == "injury":
        return cmd_run_injury(config, args)
    if args.cmd == "run" and args.workflow == "waivers":
        return cmd_run_waivers(config, args)
    if args.cmd == "run" and args.workflow == "trades":
        return cmd_run_trades(config, args)
    if args.cmd == "run" and args.workflow == "audit":
        return cmd_run_audit(config, args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
