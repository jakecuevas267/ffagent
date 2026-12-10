# Next steps

Roadmap from where the project is to the vision in [SPEC.md](SPEC.md). Updated 2026-10-09.

## The vision, in one paragraph

Every week, one agent handles the chores across all of the manager's leagues on both platforms: sets the
lineup before Thursday, catches injuries and inactives on every game day, prepares waiver claims for
Tuesday, surfaces trade targets, and tips off league-mates who are starting injured or bye-week
players. It reads from Sleeper and ESPN, ranks with a trusted expert source (Upper Hand), proposes
specific moves with evidence, stops for approval on each, and remembers what was decided. It runs
itself on the real NFL schedule, reaches the manager where they are (Discord), keeps credentials somewhere
safer than a file, and is open source so anyone with a Sleeper or ESPN league can use it.

## Where things stand

| Area | State |
|---|---|
| Foundation: models, player identity, config, CLI | Done |
| Sleeper provider | Done (official API, no auth) |
| ESPN provider | Done |
| NFL schedule: kickoffs, byes, locks, slates | Done |
| Projections | Sleeper feed for Sleeper leagues; ESPN's own for ESPN leagues |
| Slice 1 — lineup (Thursday lock) | Done, used live on all 6 leagues; judgment layer + advise node added 12/9 |
| Slice 2 — injury start/sit + IR housekeeping | Done, committed; first real game-day use Sun 10/11 |
| Slice 3 — waivers (Tuesday) | Built; first live use Tue 10/13 |
| Slice 4 — trade targets | Built (advise-first); live-checked 10/19 |
| Slice 5 — league-wide lineup audit | Built; first live use pending |
| Expert source | FantasyAPISource (premium) through the projection gateway; Upper Hand still pending access |
| Review surface | CLI only |
| Scheduling | Manual (`ffagent run …`, `--watch` for game days) |
| Credentials | AWS SSM Parameter Store in use; `.env` holds only the backend selection |

Tests: 192 offline, 4 opt-in live. Slices 1 and 2 are committed; slice 3 groundwork is not yet.

## Immediate

- [x] Commit slice 2 (injury workflow, IR housekeeping, Sleeper IR-slot fix). `ad56c3e`
- [ ] Sunday 10/11: first real `ffagent run injury --watch`. Capture what was noisy, what was missed,
      and whether "Doubtful = bench" and "Questionable = watch" are the right defaults.
- [ ] Wednesday 10/14: first real `ffagent run lineup` review for week 6 (not a dry run), to see
      the approve/reject flow and the checklist on the phone.

## Slice 3 — Waivers (Tuesday)

What it should do: for each league, rank available players against my needs (byes, injuries,
positional weakness), pick a drop for each add, size the claim (FAB amount, or claim order for
priority leagues), and chain fallbacks so a lost claim falls through to the next.

Needs before it can be built:
- [x] ESPN transactions view (`mTransactions2`): waiver claims incl. pending with bids, free-agent adds. Done 10/9.
- [x] Sleeper trending adds/drops wired into the provider. Done 10/9.
- [ ] Each league's waiver processing time: Sleeper `waiver_day_of_week` + `daily_waivers` + `daily_waivers_days`
      (a bitmask; encoding still to decode), ESPN `waiverProcessDays` + `waiverProcessHour`. Not needed while runs are manual.
- [x] Rest-of-season value: expert season projections / 17 as points per game; platform next-week projection as fallback.

Defaults in place (tune after a real Tuesday): FAAB 15/7/3% of remaining budget by gain tier, capped one above the richest rival; priority leagues claim only on clear upgrades (≥ 4 ppg), marginal adds listed as post-waiver pickups.
- [ ] Waiver processing times per league, so the run can say "claims process Wed 03:00".
- [x] ESPN `droppable` flag honoured in the drop logic.
- [x] Sleeper trending adds/drops drive speculative fliers and "being dropped" flags in every league.

## Slice 4 — Trade targets

Score each team's positional strength from rest-of-season values against the league median, treat
injuries as needs on both sides, match my surplus to their need, and draft offers inside a fairness
band with a message to send.

- [ ] Needs rest-of-season rankings or trade values; this is the slice that most wants Upper Hand.
- [ ] Trade deadline per league is already read (date on ESPN, week on Sleeper).
- [ ] Per-manager notes in config ("never trades RBs") — cheap to add, big effect on usefulness.

## Slice 5 — League-wide lineup audit

Check every team's lineup for byes, Out/IR/Doubtful starters and empty slots; draft a short notice
per affected manager for the user to send. Also covers commissioner-only leagues,
where nothing else applies.

- [x] `manager_notice` proposals from every team's lineup (10/19).
- [x] "Already told them this week" memory via approved notices' issue keys.

## After the five slices, in this order

### Phase 0 — Credentials out of `.env`
Today five values live in `.env`: ESPN `espn_s2` and `SWID`, the LLM key, and the expert API key
and URL. Replace the file with a `SecretsProvider` that the app asks by name, with three backends:

- **env / `.env`** — stays as the zero-setup default and the CI/test path.
- **OS keyring** (`keyring` library: macOS Keychain, Windows Credential Locker, Linux Secret Service)
  — free, local, right for a laptop; not reachable from inside a container.
- **AWS SSM Parameter Store, SecureString, standard tier** — the chosen remote store. Free: standard
  parameters have no charge, the AWS-managed `aws/ssm` KMS key has no key fee, and KMS request
  charges at a few dozen reads a week are negligible. Works from a laptop, a container or a cloud
  scheduler alike. (Secrets Manager is the wrong pick at $0.40 per secret per month.)
  Bootstrap: one AWS credential (an IAM user or role allowed only `ssm:GetParameter` on the
  `/ffagent/*` path and `kms:Decrypt` on `aws/ssm`) replaces five secrets on disk, and that one can
  live in the keyring or an instance role.

Alternatives looked at and why not: GCP Secret Manager's free tier is 6 active versions, which we
would exceed on the first rotation; Doppler (free, 3 users) and Infisical (free, 5 identities) are
good products but another account for a solo project; HashiCorp Vault is overkill to self-host.

- [x] `ffagent/secrets.py`: resolver over ssm / keyring / env in `FFAGENT_SECRETS` order; every credential read goes through it (10/19).
- [x] `ffagent secrets set <name>` / `secrets check [--probe]`.
- [x] ESPN cookie probe in `check --probe`.
- [x] Values never printed; `set` prompts without echo.
- [x] docs/CREDENTIALS.md: AWS setup commands and the IAM policy.
- [x] SSM parameters and the read-only `ffagent` IAM user created; `FFAGENT_SECRETS=ssm,env` live; `.env` holds no secrets (10/19).

### Phase A — Docker, with a demo mode
Containerize the CLI so setup is `docker compose run ffagent …` on any machine, so the UI and
scheduler later run in the same image, and so a reviewer with no leagues and no keys can see every
workflow run in under a minute.
- [x] `Dockerfile` (python 3.12-slim, non-root), `compose.yaml` with `data/`, `ffagent.yaml`, `playbook/` and
      `~/.aws` (read-only) mounted; AWS variables passed through (10/19).
- [x] **Demo mode** (`ffagent demo`): providers backed by the recorded fixtures
      (synthetic Sleeper league, scrubbed ESPN leagues, projections, trends, stats, schedule), a fixed
      clock, deterministic rules on by default and the advise node on if a key is present. Runs
      lineup, injury, waivers, trades and audit end to end with the approve/reject flow and
      checklist. No credentials, no network.
- [x] `docker compose run --rm ffagent demo` is the first command in the README.
- [x] CI (GitHub Actions): lint, offline tests on 3.12, demo smoke run, image build, demo inside the image (10/19, green).
- [x] README: one-command demo; venv documented as the dev path.

### Phase A2 — Deployment module (the production story)
Infrastructure as code for the two targets, same image. Written and validated 12/9 (`deploy/terraform`,
[docs/DEPLOY.md](DEPLOY.md)); nothing applied yet.
- [x] Config bundle: `ffagent.yaml` + playbooks in a private versioned bucket, fetched at startup when
      `FFAGENT_BUNDLE` is set (`ffagent/bundle.py`; only those two kinds of file are accepted).
- [x] EC2: small instance (t4g.micro) with an instance role (read `/ffagent/*` + the bundle), Docker and an
      `ffagent` wrapper on first boot, Session Manager only (no SSH, no inbound). For the maintainer's daily use.
- [x] ECS Fargate: cluster, task definition with the task role instead of keys, EFS for `/app/data`, CloudWatch
      Logs, EventBridge Scheduler rules per workflow (`--dry-run` reports until approvals have a surface), a
      desired-count-0 service slot for the UI.
- [x] Image published to GHCR (amd64 + arm64) by CI on green `main`; `deploy` workflow assumes a GitHub OIDC
      role (`deploy/terraform/github_oidc`) scoped to one cluster; inert until repository variables are set.
- [x] CI validates every Terraform root (`tofu fmt -check`, `init -backend=false`, `validate`).
- [ ] Apply: bundle → ec2 (or fargate) → github_oidc, in the maintainer's account; first live run from the host.
- [ ] After a role-based host works, delete the `ffagent` IAM user's access key: roles are the only path.
- [ ] Later: remote Terraform state (S3 backend) once more than one person applies; a managed database
      instead of SQLite-on-EFS once Phase B needs concurrent writers.

### Phase B — UI to trigger everything
A local web UI (served from the container) that replaces the terminal as the review surface:
buttons for each workflow per league, the proposal list with approve/reject/edit and the checklist,
run history and what was decided, status lines (sources, pending claims, verify results), and the
game-day watch as a live panel.
- [ ] Thin HTTP layer over the same graphs (the CLI and UI share one code path; the interrupt/resume
      contract is the API).
- [ ] Review page per run; decisions persist through the same store.
- [ ] Settings page for `ffagent.yaml` values that are safe to edit (leads, thresholds, max claims).
- [ ] Discord notifier can then just deep-link into the UI.

### Phase B2 — Matchup dashboard (right after the UI)
One screen showing every league where the manager has a team: this week's matchup, live score for
both sides, points still to come, and the chance to win, updating through the game windows.
- [ ] **Live scoring:** Sleeper weekly matchups carry live `points` per team and `players_points`;
      ESPN's matchup/scoreboard views carry live totals and a live projected total. Poll on game
      days (same cadence rules as the injury watch; Sleeper's rate limit is generous).
- [ ] **Points to come:** for each side, the starters whose game has not started or is in progress,
      with remaining projection (projection scaled by game progress for in-progress players).
- [ ] **Win probability:** neither platform exposes one through its API, so compute it: current
      score plus the sum of remaining projections per side, with per-player variance (expert rank
      spread as the proxy already used elsewhere), Monte Carlo or a normal approximation; report
      the probability and the swing players (whose outcome moves it most).
- [ ] **Opponent context reused:** the same my-vs-their projected totals feed the lineup advise node
      (favored → floor, underdog → ceiling), so this is built once and shared.
- [ ] **UI:** a dashboard page with one card per league (score, probability, time remaining, swing
      players), auto-refresh on game days, and a drill-down to both lineups with per-player status.
- [ ] Standings and playoff picture per league as a secondary panel (records, points for, seed).

### Phase C — Evals (last, and a long one)
Comprehensive evaluation of every workflow, deterministic and LLM-judged, with frozen weekly
snapshots as the datasets. This is the step we spend real time on; nothing ships after it without
passing it.
- [ ] **Snapshot recorder:** each real run stores its full inputs (rosters, statuses, projections,
      schedule, free agents, settings) so any past week can be replayed exactly.
- [ ] **Deterministic evaluators** (pure, run on every PR):
      lineup optimality against brute force on small rosters; no invalid players, slots or locks in any
      proposal; bids never exceed budget or caps; IR rules per league honoured; waiver drops never
      empty a slot; idempotence (same inputs, same proposals); rejection memory holds; verify logic
      against recorded transactions.
- [ ] **Hindsight evaluators** (replay against what actually happened):
      lineup proposals vs actual points scored; injury swaps vs who actually played; waiver pickups vs
      their production over the following weeks; trade targets vs subsequent value. Reported as
      distributions over the season, not pass/fail.
- [ ] **LLM-as-judge** (opt-in, real model, rubric-scored):
      rationale cites the evidence shown; no player, team or number appears that is not in the inputs;
      checklist steps are unambiguous on a phone; close calls are explained as close; manager notices
      are polite and specific; consistency across leagues for the same situation.
- [ ] **Harness:** one command runs everything, writes a report per workflow with trends over
      snapshots, and gates merges on the deterministic set.
- [ ] **Expert-source evals:** coverage and match rate of the external source against platform rosters
      per week, alias misses, and value-scale sanity (expert vs platform agreement).

## Cross-cutting

### Expert source
- [ ] The publisher's answer on Upper Hand access (sanctioned export or endpoint). Then an `UpperHandSource`.
- [x] FantasyAPISource as the first `ExpertSource` behind a gateway with per-player fallback (10/9).
- [ ] Use FantasyAPISource ECR tiers for close calls and its injuries feed (practice reports, probability of playing) in the injury run.
- [ ] Nickname/alias table for the few unmatched rows (e.g. Hollywood/Marquise Brown, Bam/Zonovan Knight).
- [ ] Fallback if Upper Hand stalls: a manual CSV source (`rank,name,pos,team`) dropped in `data/rankings/`.
- [ ] Freshness gate: a workflow that needs week-N rankings and only finds week N-1 should say so.

### LLM advise node (slices 1, 3, 4) and the playbook
- [x] Deterministic playbook rules for waivers (holds, potential, construction, swaps, flags, backfields, need), tested from the manager's cases (10/14).
- [x] `advise` node for waivers: playbook + candidate set with facts + league profile + recent decisions in;
      structured, validated proposals with a named principle per rationale out (10/14).
- [x] Same node for lineups (slice 1): locks, close calls vs corrections, floor/ceiling from the matchup, coded
      rules (TE at flex, QB1, committee backs, hot streaks) and the LLM deciding close calls with `playbook/lineup.md` (12/9).
- [ ] Lineup judgment gaps the playbook names but the agent cannot see yet: team offense quality (compute team
      points per game from weekly stats), QB-injury cascade onto his receivers (depth-chart QB1 change week to
      week), opponent defense vs position and Vegas lines (source TBD), practice reports (expert news endpoint).
- [ ] Anthropic key in SSM returned 401 on 12/9: rotate it (`ffagent secrets set ANTHROPIC_API_KEY`) and re-run
      `run lineup --dry-run` to see the node decide real close calls.
- [x] Trades advise node with `playbook/trades.md` (10/19).
- [x] Recent performance facts (last 3 weeks points, snap share, targets) from Sleeper weekly stats.
- [ ] Playbook rules are format-conditional (discovered attributes), never league-specific; personal
      playbooks are git-ignored, templates ship.
- [ ] DB-backed league profile snapshot per season (settings as detected) for reproducible runs and evals.
- [ ] Manager tendencies derived from the transactions feed (claim frequency, FAAB spend, trade activity),
      stored per league in the DB; the generic form of "what the other managers do".
- [ ] Extra facts for the node: expert rank spread (floor/ceiling proxy), practice reports and probability
      of playing, my-vs-opponent projected totals; news endpoint probe.
- [ ] Data sources still wanted: defense-vs-position matchup strength, Vegas spreads and implied totals,
      usage (snap/target/carry share, red-zone touches), a timestamped news feed.

### Manager tendency mining from past seasons (do together with the manager; old inactive ESPN leagues hold most of the history)
The platforms keep prior seasons, so the manager's past decisions are a labeled dataset that
nobody has to write down. Derive tendencies per workflow, conditioned on format, and store them in
the DB as facts for the advise node and as hindsight datasets for Phase C.
- [ ] Sleeper: walk each league's `previous_league_id` chain; per season pull settings, weekly matchups
      (every lineup the manager set, with actual points), transactions (claims, bids, adds, drops,
      trades), rosters. No auth.
- [ ] ESPN: `leagueHistory` for prior seasons with the same views, same cookies.
- [ ] Lineups: deviation from projection-optimal and whether it paid; Questionable starts by slate;
      flex preference by position; floor/ceiling behaviour when favored vs underdog.
- [ ] Waivers: claim frequency, positions chased, FAAB bid sizes and win rate, how fast pickups were
      cut, what was held through injuries, how trends preceded adds.
- [ ] Trades: frequency, what is given and received, timing vs the deadline.
- [ ] Store as a per-manager, per-format profile in SQLite; expose a `ffagent history` command to
      import and summarize; the node receives the relevant slice as "what this manager has done".
- [ ] Reuse the imported seasons as Phase C hindsight evals from day one.

### Notifications
- [ ] Discord notifier: post the review payload, approve/reject by reaction or reply.
- [ ] Until then, `--watch` in a terminal is the game-day channel.

### Automation (after Phase B; the UI's run buttons become the scheduler's hooks)
- [ ] `ffagent due`: print which workflows are due now from the slate calendar and league settings.
- [ ] `ffagent tick` on cron/launchd: run what's due, idempotent via the run ledger.
- [ ] Decide where it lives: laptop (misses Sunday mornings when asleep), small VPS, or
      scheduled GitHub Actions with the SQLite file persisted.

### Credentials
See Phase 0 above.

### Open-source readiness
- [x] Name: `ffagent`. License: MIT. Public at github.com/jakecuevas267/ffagent (10/9).
- [ ] CI: offline tests on every push; live contract tests nightly in season on the maintainer's leagues only.
- [ ] README walkthrough for a stranger's league, `ffagent.example.yaml`, contributing notes.
- [ ] Make sure no fixture ever carries personal data (recorder already scrubs; add a CI check).

## Submission readiness (what an agent-focused reviewer looks for)

Honest audit of the project against the things reviewers at agent companies weigh. "Have" means it
exists today; the rest is scheduled.

| Signal | Status |
|---|---|
| Runs with one command, no accounts | Have (`ffagent demo`, Docker or venv) |
| Real agent architecture: graph, state, interrupts, resume, checkpoints | Have (LangGraph, SQLite saver) |
| Human-in-the-loop that is real, not a prompt | Have (interrupt/resume, decisions remembered, verification next run) |
| Deterministic layer vs model layer, with the model constrained | Have (rules + candidate sets + validated structured output) |
| Provider-agnostic LLM, graceful degradation when the model fails or is absent | Have |
| User-owned behaviour (playbooks) and few-shot from the user's own decisions | Have |
| Secrets handled properly (resolver, least privilege, no keys in repo, roles on hosts) | Have (roles in the deploy module) |
| Tests: unit, provider contracts on recorded fixtures, graph tests with fakes, opt-in live | Have (300+) |
| CI running them | Have (GitHub Actions) |
| Containerized, reproducible environment | Have |
| Infrastructure as code | Have (Terraform: bundle, EC2, Fargate, GitHub OIDC; validated in CI) |
| **Evals**: deterministic, hindsight, LLM-as-judge, gating merges | Phase C (the biggest differentiator) |
| Observability: structured logs, tracing of graph runs and model calls, token/cost per run | **Missing** — add LangSmith or OpenTelemetry tracing and a per-run cost line |
| Snapshot/replay of real runs for debugging and evals | Phase C (recorder); start it earlier if cheap |
| Resilience: retries with backoff on provider calls, rate-limit handling, timeouts | Partial (throttle, cache, fallbacks); add retries |
| Architecture doc with a diagram, and a 5-minute walkthrough | **Missing** — README diagram + a recorded demo (GIF or short video) |
| Clean public repo: license, contributing guide, changelog, no personal data | Have license and scrubbing; add CONTRIBUTING and CHANGELOG |
| Type checking and pre-commit hooks | **Missing** — mypy (or pyright) in CI, pre-commit with ruff |
| Prompt and playbook versioning | Have (git); add a prompt changelog once prompts stabilise |
| Safety posture written down: what the agent will never do, validation, approvals | Partly in SPEC; add a short SECURITY/SAFETY note |

- [ ] Tracing and per-run cost reporting (LangSmith or OTel; config-gated).
- [ ] Retries with backoff for Sleeper, ESPN, expert API and the model; one place, tested.
- [ ] README: architecture diagram, "how a run works" walkthrough, demo GIF.
- [ ] CONTRIBUTING.md, CHANGELOG.md, a short SAFETY.md.
- [ ] mypy or pyright in CI; pre-commit with ruff.

## Known gaps and debt

- ESPN `lineups()` is current-week only (past weeks need the matchup view with a scoring period).
- Sleeper projections endpoint is undocumented; the live tests are the early warning.
- ESPN `DAY_TO_DAY` maps to Questionable, which may be noisier than it should be.
- ESPN leagues that allow Out players on IR are not detected; IR-designated only is assumed.
- `ffagent leagues` prints ESPN rosters in roster order rather than slot order.
- The "no replacement on the bench" case only warns; proposing a free-agent pickup belongs to slice 3.
- A rejected proposal is remembered for the week by (kind, slot, in, out); a changed projection does
  not reopen it, which is probably right but untested in practice.
