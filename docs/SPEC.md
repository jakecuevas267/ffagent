# ffagent — Fantasy Football Weekly Agent

Spec and test-driven design. Status: draft v0.2 (2026-10-08). `ffagent` is a placeholder name.

## 1. Purpose

A LangGraph agent that does the weekly fantasy football chores across any number of Sleeper and ESPN leagues: waiver targets, lineup setting, game-day injury checks, trade targets, and a league-wide audit that catches other managers starting injured or bye-week players so you can give them a heads-up. It reads league data, combines it with a trusted expert source, proposes specific actions, and stops for human approval on every one.

The agent **never writes to a league**. Neither platform has a supported write API, so an approved action becomes a checklist item the human executes in the app. The agent then verifies on its next read that the move happened.

### Goals

- One normalized view of every league regardless of platform.
- Runs triggered by the real NFL schedule and each league's own settings, not fixed weekdays.
- Every recommendation is traceable to data: rank, projection, injury status, roster need.
- Open source: leagues, credentials, expert sources, LLM provider and notification channel are all configuration or plugins.

### Non-goals (v1)

- Automated roster moves, waiver claims or trade offers.
- Draft assistance, DFS, best ball, betting.
- Its own projection model. It consumes rankings; it does not produce them.
- A web UI.

## 2. Data sources

| Source | Access | Auth | Notes |
|---|---|---|---|
| Sleeper | Official REST API, read-only | None | 1,000 calls/min. Player dump (~5MB) at most once a day. No free-agent endpoint: free agents = all players minus rostered. |
| ESPN | Unofficial v3 endpoints, called directly with httpx (`lm-api-reads.fantasy.espn.com`), views `mSettings/mTeam/mRoster/mMatchup/mStatus` and `kona_player_info` for the player pool | `espn_s2` + `SWID` cookies for private leagues | Can break without notice. Cookies expire; a 401 raises `AuthExpired` with the fix. Read-only in this project. ESPN player ids are kept as `espn:<id>`; the Sleeper crosswalk is used only when a source keyed by Sleeper ids is needed. |
| NFL schedule | Sleeper `/state/nfl` for the current week; kickoff times, game status and teams on bye from ESPN's public scoreboard feed | None | Unofficial but verified 2026-10-08. Sleeper's player `bye_week` field is empty, so byes come from here. |
| Expert source | Plugin. First implementation: Upper Hand Fantasy (paid, login-gated SPA, no public API) | User's own session | Ingestion method is an open spike (section 10). |

### Projection sources for the proof of concept

Until Upper Hand access is settled, rankings come from platform projections, which are good enough to prove the workflows:

| Source | Access | Keyed by | Notes |
|---|---|---|---|
| Sleeper projections (`api.sleeper.app/projections/nfl/{season}/{week}`) | Undocumented but public, no auth | Sleeper id | Weekly `pts_ppr` / `pts_half_ppr` / `pts_std` plus raw stat lines, so points can be recomputed under any league's scoring. Default source for Sleeper leagues. Verified 2026-10-08. |
| ESPN projections (`kona_player_info` view) | Unofficial, no auth needed for the public default league | ESPN id | Weekly projected points under ESPN's default scoring sets. Default source for ESPN leagues. Verified 2026-10-08. |
| FantasyAPISource | Official REST API, key in `FANTASY_INFORMATION_SOURCE_API_KEY` | Yahoo id, then name/position/team | Weekly projections as stat lines (scored per league on Sleeper; the format's points total on ESPN), ECR rankings with tiers, injuries with practice reports. Premium tier needed: the free tier caps responses at 10 players. Used through the projection gateway when the key is set. |
| Upper Hand Fantasy | Pending sanctioned access | Name | The manager's trusted source; slots in as another `ExpertSource` without changing the workflows. |

Scoring settings are read from each league automatically, so projections built from raw stat lines are scored per league rather than assuming PPR.

### Projection gateway

`ProjectionGateway(default, expert)` is what the workflows call. It always loads the platform's own projections, then, if an expert source is configured, overlays the expert's numbers for every player it can match. Players the expert does not cover keep the platform number; if the expert call fails (auth, rate limit, network) the run proceeds on platform numbers and says so. Every proposal's evidence names the source behind each number, and each run prints a one-line source report. Kickers and defenses always come from the platform, because expert stat lines for them do not map onto league scoring.

### Expert source rules

- Paid content is never committed, logged at info level, or included in test fixtures. Fixtures for expert sources are synthetic.
- Each `RankingSet` carries `source`, `kind`, `format`, `week` and `as_of`. A workflow that needs week-N rankings and finds only stale ones interrupts and asks whether to wait or proceed without.
- The agent works with zero expert sources configured, falling back to platform projections, and says so in its rationale.

## 3. Domain model

Pydantic models in `ffagent/domain`. Providers map into these; nothing downstream sees platform-specific shapes.

- `LeagueRef` — platform, league id, season, my team id, display name.
- `LeagueSettings` — roster slots, scoring rules, format (redraft/keeper/dynasty), waiver type (FAAB, rolling, reverse standings), waiver processing schedule, trade deadline, lineup lock mode.
- `Player` — canonical id, name, position(s), NFL team, bye week, injury status, practice status, platform ids.
- `Team` — owner, roster entries (player, slot, starter/bench/IR), record, FAAB remaining or waiver priority.
- `Matchup` — week, my team, opponent, projected and actual points.
- `Transaction` — adds, drops, trades, with timestamps.
- `RankingSet` — ordered entries of (player, rank, tier, optional value, optional FAB recommendation).
- `Slate` — a calendar date with one or more NFL games, their kickoff times and teams.
- `ProposedAction` — kind (`add_drop`, `waiver_claim`, `lineup_swap`, `trade_offer`, `manager_notice`), league, payload, rationale, evidence list, confidence.
- `Decision` — action id, verdict (`approved`, `edited`, `rejected`), edited payload, note, timestamp.

### Player identity

The canonical id is the Sleeper player id; the Sleeper player dump carries cross-references to ESPN ids. Expert-source names resolve by normalized name + position + team. A name that does not resolve exactly goes on an `unresolved` list shown to the human. The agent never guesses a match.

## 4. Architecture

Python, LangGraph. Python is the right choice here: `espn-api` is the most maintained ESPN client and is Python-only.

```
ffagent/
  domain/       models, player identity
  providers/    LeagueProvider protocol; sleeper.py, espn.py
  sources/      ExpertSource protocol; upperhand.py, manual.py
  schedule/     slate calendar, trigger computation
  analysis/     pure functions: lineup, waivers, injuries, trades
  graphs/       state, shared nodes, one graph per workflow
  review/       CLI review surface, notifier plugins
  store/        SQLite: checkpoints, cache, decisions, run ledger
  cli.py
tests/
  unit/  graph/  contract/  fixtures/
```

### Protocols

```python
class LeagueProvider(Protocol):
    def settings(self, ref: LeagueRef) -> LeagueSettings: ...
    def teams(self, ref: LeagueRef) -> list[Team]: ...
    def matchup(self, ref: LeagueRef, week: int) -> Matchup: ...
    def free_agents(self, ref: LeagueRef) -> list[Player]: ...
    def transactions(self, ref: LeagueRef, week: int) -> list[Transaction]: ...
    def lineups(self, ref: LeagueRef, week: int) -> dict[TeamId, list[RosterEntry]]: ...  # every team's starters

class ExpertSource(Protocol):
    name: str
    def rankings(self, kind: RankingKind, fmt: ScoringFormat, week: int | None) -> RankingSet | None: ...
```

### Layering rule

Arithmetic lives in `analysis/` as pure, deterministic functions. The LLM is used only to (a) break ties and weigh context the numbers miss, (b) write rationales, and (c) draft trade messages. Every player an LLM node names is validated against the league's actual roster and free-agent sets; an unknown player fails the node rather than reaching the human.

The LLM is created through `init_chat_model`, so the provider is configuration. Default: Claude.

### Shared graph shape

Each workflow is its own `StateGraph`, built from shared nodes:

```
resolve_leagues → load_league_context (fan-out, one branch per league)
               → load_expert_rankings → [freshness gate]
               → analyze (deterministic) → propose (LLM + validation)
               → human_review (interrupt) → build_checklist → record
```

- Fan-out uses `Send`, so one failing league (for example expired ESPN cookies) is reported and skipped without blocking the others.
- Thread id is `{workflow}:{league}:{season}:{week}:{slate?}`. Re-running a trigger resumes or no-ops; it never duplicates.
- Checkpointer: `SqliteSaver`. Interrupted runs survive restarts and can wait days.

### Human-in-the-loop contract

`human_review` calls `interrupt()` with a list of `ProposedAction`s. It resumes with one `Decision` per action. Rules:

- Nothing is ever marked actionable without an `approved` or `edited` decision.
- Editing changes the payload (swap the drop candidate, change the FAB bid) and re-runs validation before the checklist is built.
- Rejecting with a note is stored and fed to later runs in the same week, so the agent does not re-propose the same thing.
- A run with nothing to propose does not interrupt. It sends a one-line "no changes" notice.
- Pending reviews expire at the relevant deadline (waiver processing, kickoff) and are recorded as `expired`.

Because the agent cannot write, `build_checklist` emits manual steps with deep links into the app. A `verify` step at the start of the next run for that league compares approved actions against the league's transactions and lineup and flags any that were not carried out.

## 5. Scheduling

**v1 is triggered manually.** `ffagent run <workflow> [--league]` runs a workflow now, and `ffagent due` prints which workflows the schedule logic thinks are due so the human can run them. The run ledger still records every run, so re-running is idempotent.

The schedule logic itself is built in v1 because it is needed to scope work (which slate, which week, which leagues have waivers pending). Wiring it to a scheduler is a post-v1 step: `ffagent tick`, called on an interval by cron, launchd or GitHub Actions, will compute due runs from the slate calendar and league settings, consult the run ledger, and start only what has not run.

The agent has no fixed weekdays:

| Workflow | Trigger | Default |
|---|---|---|
| Waivers | Lead time before each league's next waiver processing | 18h before; usually lands Tuesday |
| Lineup | Lead time before the first kickoff of the NFL week | 24h before; usually lands Wednesday night for a Thursday game |
| Injury watch | For every slate in the week: morning of, and before each kickoff window once inactives are published | 9am local, and 75 min before kickoff |
| Trade targets | After the week's waivers process, and on demand | Usually Wednesday |
| League audit | Same cadence as injury watch, plus once after the week's first lineup run for byes | — |

"Every slate" covers Thursday, Sunday and Monday, and equally Saturday games late in the season, holiday games and international early kickoffs, with no special cases. All lead times are per-league configurable.

## 6. Workflows

### 6.1 Waiver targets

Inputs: free agents, my roster, FAAB remaining or waiver priority, league-mates' rosters and budgets, expert waiver rankings with FAB recommendations, trending adds, upcoming byes and injuries on my roster.

Deterministic: rank available players by expert rank adjusted for my positional need; pick a drop candidate per add (lowest rest-of-season value that is not a required starter); scale the recommended FAB percentage to my remaining budget and cap it by what competing teams can bid.

Output per league: ordered claims, each with add, drop, bid or priority order, and rationale. Fallback claims are ordered so a lost bid falls through to the next.

Value scale (as built): rest-of-season points per game. Source order: the expert API's full-season projections scored under league rules and divided by 17; otherwise the platform's next-week projection. Injured players are discounted by status (Questionable 0.9, Doubtful 0.7, Out 0.4, IR 0.2). A pickup's gain is the change in best-lineup value if he would start, or 40% of his value gap over the drop if he only adds depth, plus a bonus for covering a starter's bye next week. The drop is the cheapest roster player whose removal still lets every starting slot be filled; IR occupants and undroppable players are never cut. FAAB bids are 15% / 7% / 3% of remaining budget by gain tier, at least the league minimum, never more than one above the richest rival. Priority leagues get a claim only for clear upgrades (≥ 4 ppg gain); smaller gains are listed as free-agent pickups after waivers clear. Pending claims are shown and not duplicated; approved claims are checked against the roster on the next run.

Playbook rules (deterministic, named, cited in every proposal; from the manager's cases): **holds** — positional value (QB/TE top-12, RB/WR top-24 rest-of-season), injured starters (short-term statuses; park on IR, drop only if out for the season; always in dynasty), NFL starters (depth chart #1), my current and value-optimal starters; **potential** — rookies/second-year players and RB handcuffs are never dead spots and are only cut for a clear upgrade or a flagged add; **roster construction** — one K, one DEF, at most two QBs (three in superflex), two TEs, extras are the first drops; **swaps** — K and DEF are only replaced by the same position, a skill player is never dropped for a K/DEF; **pickups** — team RB1, starting WRs, handcuffs behind an injured starter, rookies are flagged; one back per backfield (depth order decides); depth at a position where one of my starters is hurt counts 1.5×. Facts come from Sleeper's player database (depth chart, experience) for every platform via the crosswalk, and the expert API's rest-of-season positional ranks.

Advise node (as built): when an LLM is configured (`llm.model`, provider key in the environment, `--no-llm` not set), the deterministic layer's output becomes a candidate set instead of the answer. The node receives the manager's playbook (`playbook/waivers.md`, personal and git-ignored; the example template otherwise), the league profile as discovered, every roster player with facts (value, rest-of-season positional rank, depth chart, experience, injury, last-3-weeks points/snap share/targets, holds, potential, construction), the candidates (deterministic claims, trending availables, top of the pool) with flags, the droppable players, and the manager's recent decisions with notes. It returns structured proposals, each naming the principle applied, plus watch notes and any hold it would question. Validation drops anything not in the candidate or droppable sets, caps bids at the budget and the count at `max_claims`; on any failure the deterministic proposals stand and the summary says so. Temperature 0; provider-agnostic via `init_chat_model`.

Trends: Sleeper's trending adds/drops feed (24h counts across all Sleeper users) is the pickup-trend signal for every league, including ESPN, mapped through the `espn_id` crosswalk. It does two things value cannot: it surfaces players value does not yet see (no NFL team, returning from injury, breaking news) as **speculative fliers**, proposed only when a dead roster spot exists (a drop worth nothing over replacement) and only for a minimal bid (2% of FAAB) or no priority; and it flags players on my roster that everyone else is dropping. The five most-added available players are always listed with context, proposed or not.

### 6.2 Lineup

Deterministic: fill roster slots to maximize expert weekly rank (fallback: platform projection), honoring slot eligibility, byes and injury status. Flex decisions within a small rank margin are marked as close calls and passed to the LLM with matchup context.

Output: full starting lineup as a diff against the current one. Players in the week's earliest games are highlighted because they lock first. If the lineup is already optimal, no interrupt.

Judgment layer (as built, 2026-12-09): the optimizer's moves are split into **corrections** (the outgoing player cannot play, a lock is involved, or the gain is above `lineup.judgment_margin`, 2 ppg by default) and **close calls** (everything else, plus every starting spot the projection's pick holds by no more than the margin). Corrections are proposed as before. Close calls belong to the manager: with the LLM on, the advise node decides each one against `playbook/lineup.md` and must pick one of the two players, naming the principle; off, the coded rules decide only when they all point one way and otherwise the current starter stays, with the choice listed in the summary. Coded rules, each a sentence in the playbook: **locks** (expert ROS rank at or above `lineup.lock_ranks`, default QB 8 / RB 15 / WR 15 / TE 5; a lock already starting is never a close call, a benched lock is forced in when his projection is missing or the displaced starter is within `lineup.lock_max_gap`, 4 ppg); WR/RB over a TE outside the top `lineup.top_te` at a flex spot; ride the QB1 at the QB slot; lead back over a committee back (depth chart); hot streak (3-week average 20% above projection); **floor vs ceiling** from the matchup: my projected total vs the opponent's current starters under league scoring, floor by default, ceiling only when behind by `lineup.underdog_margin` (15) or more, decided by the better worst week (floor) or best week (ceiling) over the last three. The node also sees each player's recent points, snap share, targets, depth chart, ROS rank, injury and volatility, the league profile, and the manager's recent lineup decisions with notes. Judgment swaps carry the principle in the rationale and `judgment: true` in the payload.

### 6.3 Injury watch

Runs per slate. Compares each league's current lineup with fresh injury, practice and inactive data for players on that slate's teams.

Proposes a swap when a starter is out, doubtful, inactive, or downgraded since the last approved lineup, with the best eligible replacement whose game has not started. If the bench has no viable replacement, proposes a free-agent add where the league allows same-day pickups. Also flags starters in later slates who are trending the wrong way, so the human can hold a bench option from a later game.

### 6.4 Trade targets

Deterministic: score every team's strength per position from starters' rest-of-season values against the league median, with injured players discounted by expected absence. Identify my surplus and need positions and each other team's. A candidate partner is a team whose need matches my surplus and whose surplus matches my need. Generate offers that are within a fairness band on trade values and that improve both starting lineups.

Injuries drive this directly: an injury on my roster creates a need; an injury on another roster creates a partner.

Output: up to N ranked offers per league, each with give, get, the lineup effect for both sides, and a drafted message to the other manager. The human sends the offer. Skipped after the league's trade deadline.

Trade targets (as built): every roster in the league is valued on the rest-of-season ppg scale with the same facts as waivers. A team's positional strength is its optimal lineup's value per position; the league median defines need and surplus (bench value over replacement, or starters above the median). Partners are teams whose surplus is my need and whose need is my surplus. Offers are 1-for-1 and 2-for-1 packages inside a fairness band (±30% of the larger side) that raise my lineup by at least 1 ppg and lower the partner's by at most 0.5 ppg; positional-value holds are never given; no player appears in two offers. With the LLM on, the offers are candidates: the node picks, explains with a principle from `playbook/trades.md`, and writes the message; otherwise a template message is drafted. Deadline-aware (ESPN date, Sleeper week). Approved offers are verified next run by whether the players actually moved.

### 6.5 League audit (other managers' lineups)

Runs over every team in every league, not just mine. For each team's current starting lineup, flags:

- a starter on bye this week;
- a starter who is out, on IR, suspended, doubtful, or declared inactive;
- an empty starting slot;
- optionally, a starter whose game has already finished with zero snaps (caught late, still useful for a Monday-night swap elsewhere).

Each flag is scoped to what can still be fixed: a player whose game has started is reported but marked unfixable. Trade-target analysis (6.4) reuses the same findings, since a manager starting an injured player is also a manager with a need.

Output: one `manager_notice` per affected team with the issues, the obvious bench fix if one exists, and a short drafted message. The human approves which notices to send and sends them in the league chat or directly; the agent does not message anyone. Teams already flagged earlier in the same week are not re-flagged unless something new appears, so a manager who chooses to leave a player in is not nagged.

Deterministic: all of it. No LLM is needed beyond phrasing the message, and the message template works without one.

### 6.3a IR housekeeping (part of injury watch)

Every injury run also checks the IR slots: a player sitting in IR whose status is no longer IR-eligible is proposed for activation (both platforms block other roster moves until this is fixed), and an IR-eligible player on the active roster is proposed for an open IR slot, starters first. Eligibility follows each league's rules: Sleeper exposes `reserve_allow_out/doubtful/sus/na/dnr/cov` flags and `reserve_slots`; ESPN defaults to IR-designated players only. Leagues without IR slots get no IR proposals. Taxi squads are left alone.

## 7. Configuration

```yaml
# ffagent.yaml (committed example uses placeholders)
season: 2026
timezone: America/Denver
llm: { model: "anthropic:claude-fable-5-1" }
leagues:
  - { platform: sleeper, league_id: "…", me: "<username>" }
  - { platform: espn, league_id: 123456, team_id: 4 }
sources:
  - { type: upperhand }
notify:
  - { type: stdout }
schedule:
  waivers_lead_hours: 18
  lineup_lead_hours: 24
  inactives_lead_minutes: 75
```

Secrets (`ESPN_S2`, `ESPN_SWID`, LLM keys, expert-source session) come only from the environment or `.env`, which is git-ignored. Secrets are redacted from logs, errors and recorded fixtures. Sleeper leagues can also be auto-discovered from a username.

## 8. Test plan

Tests are written before the code they cover, in the milestone order of section 9. No test in the default suite touches the network or a real LLM.

### Unit — domain and analysis (pure functions)

- Lineup: fills standard, superflex and two-flex slot layouts; never starts a bye, out or IR player when an alternative exists; respects multi-position eligibility; stable on rank ties; reports "already optimal".
- Waivers: never proposes a rostered player; drop candidate is never a required starter; bids never exceed remaining FAAB; total of all bids respects the budget when fallbacks are chained; handles rolling-priority leagues with no bids.
- Injuries: detects status downgrades between two snapshots; ignores players whose game has started; picks only replacements whose game has not started.
- Trades: need/surplus scoring against known rosters; no offers after the deadline; every offer improves both lineups; fairness band enforced.
- League audit: flags bye, out, IR, doubtful, inactive and empty slots for every team; marks started games as unfixable; suggests a bench fix only when an eligible, unlocked player exists; does not re-flag an issue already reported this week; excludes my own team (covered by injury watch) unless asked.
- Identity: Sleeper-to-ESPN crosswalk; name normalization (suffixes, punctuation, team changes); ambiguous names land on `unresolved`, never auto-matched.
- Schedule: trigger times for a normal week, a Saturday slate, a Wednesday holiday game, an international kickoff, and a bye-heavy week; daylight-saving boundary; a tick run twice starts nothing new.

### Provider — recorded fixtures

- Sleeper and ESPN adapters map recorded responses into domain models; one fixture league per format (redraft FAAB, dynasty, rolling waivers).
- Free-agent derivation for Sleeper equals all players minus rostered.
- Expired ESPN cookies raise a typed `AuthExpired` error with a human-readable fix.
- Recorded fixtures are scrubbed: no cookies, no real usernames, no paid content.

### Graph — LangGraph with in-memory checkpointer and a fake chat model

- Each workflow interrupts with the expected actions and resumes correctly on approve, edit and reject.
- An edited action is re-validated; an invalid edit returns to review rather than reaching the checklist.
- No path reaches `build_checklist` without a decision for every action.
- An LLM response naming a player outside the roster/free-agent set fails validation.
- One failing league in the fan-out does not block the others.
- Stale expert rankings route to the freshness interrupt; no expert source routes to the projection fallback.
- A run interrupted, persisted and reloaded from SQLite resumes at the same point.
- Verify step flags an approved action that does not appear in the next read.

### Contract — opt-in, live

`pytest -m live` hits real Sleeper and ESPN endpoints with the developer's own leagues and asserts response shapes only. Run nightly in season to catch ESPN changes early. Never runs in CI for forks.

### Evaluation — opt-in, real LLM

A small set of frozen week snapshots with rubric checks on rationales (cites evidence, names no invalid players, close calls flagged). Tracked over time, not a merge gate.

## 9. Milestones

Built as vertical slices, in the order the features are used during a week. Each slice is usable end to end (data, analysis, approval, checklist, verify) before the next starts, and each is first proven on Sleeper, then on ESPN.

- **M0 Spikes.** Kickoff feed and ID crosswalk. *Done 2026-10-08.*
- **M1 Foundation.** Domain models, identity, Sleeper provider, config, `ffagent leagues`. *Done 2026-10-08 (offline tests); live check against real leagues pending.*
- **M2 Lineup (Thursday lock).** Slate calendar, projections source, lineup optimizer, first graph with interrupt, CLI review, checklist. *Done 2026-10-08 on Sleeper; verify-on-next-run and ESPN still to come.* First real use: week 6.
- **M3 Injury start/sit (game days).** Status snapshots and diffs, necessary-moves-only replacement search, rejected-move memory for the week, verification of approved lineup moves, `--watch` loop for a game day. *Built 2026-10-08; first live use pending a game day.*
- **M4 Waivers (Tuesday).** Free-agent ranking, need scoring, drop candidates, FAB sizing, fallback chains. *Built 2026-10-09; first live use Tue 10/13.*
- **M5 Trade targets.** Need/surplus per team, partner matching, fairness band, drafted messages. *Built 2026-10-19, advise-first.*
- **M6 League audit.** Every team's lineup checked for byes, injuries and empty slots; manager notices. *Built 2026-10-19.*
- **M7 ESPN provider.** *Done 2026-10-08:* settings, teams, lineups, free agents, matchups and ESPN's own league-scored weekly projections, from recorded (scrubbed) fixtures of two real leagues. Transactions view still TODO. Each later slice is checked on both platforms.
- **Phase 0 Credentials.** `SecretsProvider` with env, OS keyring and AWS SSM Parameter Store (SecureString, standard tier, free) backends; `ffagent secrets set/check`; no secret read bypasses it. *Done 2026-10-19: SSM in use.*
- **Phase A Docker + demo mode.** Containerized CLI, compose with `data/` volume; `ffagent demo` runs every workflow on recorded fixtures with no credentials; CI runs lint, tests, image build and the demo. *Done 2026-10-19.*
- **Phase A2 Deployment module.** IaC for EC2 (personal) and ECS Fargate (production story) with roles instead of keys. *Written and CI-validated 2026-12-09; apply pending.*
- **Phase B UI.** Local web UI over the same graphs: trigger workflows, review proposals, history, settings. Replaces the CLI as the review surface; Discord deep-links into it.
- **Phase B2 Matchup dashboard.** Every league's live matchup on one screen: live score, points to come, computed win probability with swing players, standings. Shares the opponent-context math with the lineup advise node.
- **Phase C Evals (last, largest).** Snapshot recorder, deterministic evaluators, hindsight replays against actual results, LLM-as-judge rubrics, one-command harness that gates merges. See NEXT_STEPS.md for the full list.
- **Also post-v1.** Scheduler-driven runs, LLM close-call node where it earns its place.

## 10. Open questions

1. **Upper Hand ingestion.** Preferred: ask the publisher for a sanctioned export or endpoint for subscribers, since this will be open source and should not encourage scraping a paid product. Fallback: a manual-file source the user drops each week's rankings into. Session-based fetching only with explicit permission.
2. **ESPN and Sleeper lock rules.** Per-game locking is assumed as the default; read it from league settings where exposed and confirm in M1/M2.
3. ~~License~~ MIT, 2026-10-09.

## 11. Decisions log

- 2026-12-09: Phase A2 written as four Terraform roots (bundle, ec2, fargate, github_oidc) plus a shared least-privilege module. Config and playbooks reach cloud hosts as an S3 "bundle" the app fetches at startup (`FFAGENT_BUNDLE`), accepting only `ffagent.yaml` and `playbook/*.md`. The image is published to GHCR by CI, so no registry or cloud key is needed to pull it. Scheduled Fargate runs are `--dry-run` reports until Phase B gives approvals a surface.
- 2026-12-09: Slice 1 gains its judgment layer and advise node. The manager's thresholds (close call 2 ppg; locks QB8/RB15/WR15/TE5 within 4 ppg; floor by default, ceiling at 15+ behind; WR/RB over non-top-5 TE at flex) came from his annotated 2026 lineups (28 deviations from projection-optimal, weeks 1–13) and live in config, with the words in `playbook/lineup.md`. Close calls are presented as choices, never as corrections.
- 2026-10-19: The project doubles as a portfolio submission: Phase A gains a credential-free demo mode, Phase A2 an IaC deployment module (EC2 for personal use, Fargate as the production story), and a submission-readiness audit in NEXT_STEPS tracks observability, retries, docs, CI/type checks and evals.
- 2026-10-19: Slice 5 (`ffagent run audit`) built: bye / Out / IR / suspended / Doubtful starters and empty slots for every team, fixable vs locked, bench fix by value, friendly notice per manager; approved notices not repeated without a new issue; `--include-me`. Covers commissioner-only leagues.
- 2026-10-19: Slice 4 (`ffagent run trades`) built: deterministic offers that help both lineups, advised and messaged by the LLM with `playbook/trades.md`.
- 2026-10-19: Matchup dashboard (live scoring, computed win probability) added as Phase B2, after the UI. Defense streaming is a weekly standing rule.
- 2026-10-14: Advise node built for waivers (playbook + facts + recent decisions → validated, principle-cited proposals; deterministic fallback). Recent performance (points, snap share, targets) from Sleeper's weekly stats for every platform.
- 2026-10-14: Slice 3 rules layer built from the manager's week-6 cases (playbook/waivers.md, local): holds, potential, roster construction, swap guards, pickup flags, backfield dedupe, need weighting. Each rule has a test derived from a case. The advise node sits on top of these constraints.
- 2026-10-14: Past seasons on both platforms will be mined for the manager's own tendencies (lineups, waivers, trades, conditioned on format) into the DB, as facts for the advise node and as hindsight eval data.
- 2026-10-14: An LLM `advise` node joins slices 1, 3 and 4. The deterministic layer produces the candidate set with facts (projections, matchup, expert rank spread as a floor/ceiling proxy, injury and practice reports, trends, my-vs-opponent projected totals) and validates legality; the node ranks and explains using a user-owned playbook (principles plus annotated examples) and the user's recent decisions as few-shot context. No fine-tuning: the decision log is too small and the behaviour must stay auditable. Supersedes "no LLM in slice 1": lineups are judgment (matchup, floor vs ceiling against the opponent, positional value), not arithmetic.
- 2026-10-08: Review surface is a CLI (`ffagent review`) for v1; Discord notifier is the first post-v1 addition.
- 2026-10-08: v1 is run manually; automatic scheduling (`ffagent tick`) is post-v1.
- 2026-10-08: Trade targets run weekly after waivers clear, plus on demand.
- 2026-10-08: Added the league audit workflow (6.5) for notifying other managers.
- 2026-10-08: Build order changed to vertical slices: lineup → injury start/sit → waivers → trade targets → league audit. Credentials stay in `.env` and runs stay manual until all five work.
- 2026-10-09: Credentials phase (Phase 0) precedes Docker: AWS SSM Parameter Store SecureString chosen as the free remote store, with OS keyring and `.env` as local backends.
- 2026-10-09: After the five slices: Docker (Phase A), then a UI to trigger and review everything (Phase B), then comprehensive evals with deterministic and LLM-as-judge evaluators as the final, largest phase (Phase C).
- 2026-10-09: Sleeper's trending feed is the trend signal for all leagues (ESPN's ownership-change numbers are not comparable and are not used). Added speculative fliers on dead roster spots.
- 2026-10-09: Slice 3 (`ffagent run waivers`) built on a rest-of-season points-per-game value scale from the expert API's season projections (week 0), platform next-week projections as fallback.
- 2026-10-09: FantasyAPISource (premium key) is the first expert source, behind a projection gateway with per-player fallback to Sleeper/ESPN. Env var `FANTASY_INFORMATION_SOURCE_API_KEY` (or `_KEY`); absent key means platform defaults, unchanged behavior.
- 2026-10-09: Sleeper IR/taxi slots come from `settings.reserve_slots` / `taxi_slots`, not `roster_positions` (provider fixed). Added IR housekeeping to the injury run at the manager's request.
- 2026-10-08: Slice 2 (`ffagent run injury [--watch]`): Doubtful is treated like Out (benched when a replacement exists); Questionable is flagged and listed under "watch" with kickoff time. Healthy starters are pinned so game-day runs never propose projection-only swaps. Decisions are remembered by content fingerprint (kind, slot, in, out) so a rejected swap is not re-asked the same week.
- 2026-10-08: ESPN provider calls the v3 endpoints directly instead of the `espn-api` library, so fixtures and tests see raw shapes. ESPN leagues use ESPN's own projections (already scored under league rules) rather than the Sleeper feed, avoiding an id crosswalk.
- 2026-10-08: Slice 1 (`ffagent run lineup`) works end to end against live Sleeper leagues. Optimizer is a greedy transversal-matroid fill (optimal, no LLM). IR/taxi players are never lineup candidates.
- 2026-10-08: Rankings for the proof of concept come from Sleeper and ESPN projections (no keys); FantasyAPISource optional; Upper Hand when available.
- 2026-10-08: Leagues where the manager is commissioner without a roster are supported; only the league audit runs there.
- 2026-10-08: M0 verified: ESPN scoreboard feed returns kickoffs and byes; Sleeper player dump has `espn_id` (4,470 active players) and injury/practice fields.
- 2026-10-08: Sanctioned Upper Hand access has been requested; ingestion decision pending that answer.
