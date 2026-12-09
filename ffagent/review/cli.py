"""Interactive review in the terminal: one prompt per proposal, then a checklist."""
from __future__ import annotations

import re
import sys
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from ffagent.domain.models import Decision

Prompt = Callable[[str], str]


def print_review(payload: dict, out=None, tz: ZoneInfo | None = None) -> None:
    out = out or sys.stdout
    tz = tz or ZoneInfo('UTC')
    loc = lambda t: localize(str(t), tz)
    s = payload["summary"]
    lg = payload["league"]
    print(f"\n== {lg.get('name') or lg['league_id']} — week {payload['week']} — {s['team']}", file=out)
    print(f"   projected {s['projected_before']} → {s['projected_after']}  (first kickoff {loc(s['first_kickoff'])})", file=out)
    if s.get("sources"):
        print(f"   {s['sources']}", file=out)
    if s.get("mode"):
        print(f"   {s['mode']}", file=out)
    if s.get("locks"):
        print(f"   🔒 locks: {', '.join(s['locks'])}", file=out)
    if s.get("advise"):
        print(f"   {s['advise']}", file=out)
    for n in s.get("notes", []):
        print(f"   📝 {n}", file=out)
    for w in s.get("warnings", []):
        print(f"   ! {w}", file=out)
    for f in s.get("flags", []):
        print(f"   ? {f}", file=out)
    for c in s.get("close_calls", []):
        print(f"   ~ close call: {c}", file=out)
    for n, p in enumerate(payload["proposals"], 1):
        print(f"\n   [{n}] {p['rationale']}", file=out)
        for e in p["evidence"]:
            print(f"       - {e}", file=out)
        if p["payload"].get("locks_at"):
            print(f"       locks at {loc(p['payload']['locks_at'])}", file=out)


def collect_decisions(proposals: list[dict], prompt: Prompt | None = None, auto_approve: bool = False) -> list[dict]:
    prompt = prompt or input  # resolved at call time so tests can patch builtins.input
    decisions = []
    for n, p in enumerate(proposals, 1):
        if auto_approve:
            decisions.append(Decision(action_id=p["id"], verdict="approved").model_dump(mode="json"))
            continue
        while True:
            ans = prompt(f"   [{n}] {p['rationale']} — (a)pprove / (r)eject / (n)ote+reject: ").strip().lower()
            if ans in ("a", "approve", "y", "yes"):
                decisions.append(Decision(action_id=p["id"], verdict="approved").model_dump(mode="json"))
                break
            if ans in ("r", "reject", "n", "no"):
                note = prompt("       why? (optional): ").strip() if ans in ("n", "no") else ""
                decisions.append(Decision(action_id=p["id"], verdict="rejected", note=note).model_dump(mode="json"))
                break
            print("       please answer a or r")
    return decisions


def print_checklist(league_name: str, steps: list[str], out=None) -> None:
    out = out or sys.stdout
    if not steps:
        print(f"\n   {league_name}: nothing approved, no changes to make.", file=out)
        return
    print(f"\n   To do in the app for {league_name}:", file=out)
    for s in steps:
        print(f"     [ ] {s}", file=out)


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")


def localize(text: str, tz: ZoneInfo) -> str:
    """Render any ISO timestamp inside a message in the user's timezone, e.g. 'Sun 11:00 MDT'."""
    def _fmt(m):
        try:
            return datetime.fromisoformat(m.group(0)).astimezone(tz).strftime("%a %H:%M %Z")
        except ValueError:
            return m.group(0)
    return _ISO.sub(_fmt, text)
