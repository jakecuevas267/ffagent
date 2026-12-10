# ffagent

A human-in-the-loop fantasy football agent for Sleeper and ESPN leagues. It reads your leagues,
combines them with an expert rankings source, proposes waiver claims, lineups, injury swaps, trade
targets and heads-ups for league-mates, and stops for your approval on every one. It never writes to
a league; you make the moves.

Design: [docs/SPEC.md](docs/SPEC.md).

## Try it in one command

No leagues, no keys, no accounts: every workflow runs on recorded data with a fixed clock.

```bash
docker compose run --rm ffagent demo
```

Or without Docker:

```bash
python3 -m venv .venv && .venv/bin/pip install -e . && .venv/bin/ffagent demo
```

Add `--interactive` to approve or reject each proposal yourself, `--workflow waivers` for one
workflow, and set `ANTHROPIC_API_KEY` to watch the advise node apply the example playbook.

## Setup

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,anthropic]"
cp ffagent.example.yaml ffagent.yaml   # add your leagues
cp .env.example .env                   # ESPN cookies, LLM key, optional FantasyAPISource key
```

Credentials can also live in the OS keyring or AWS SSM Parameter Store instead of `.env`:
see [docs/CREDENTIALS.md](docs/CREDENTIALS.md) and `ffagent secrets check`.

Projections come from Sleeper and ESPN by default. Set `FANTASY_INFORMATION_SOURCE_API_KEY` to a
FantasyAPISource API key (premium tier) and their projections take over for every player they cover; the
platform numbers fill the rest, and each proposal says which source it used.

With Docker, the same commands run as `docker compose run --rm ffagent <command>`; `data/` is
mounted for state and `~/.aws` read-only for SSM-backed secrets.

## Use

```bash
.venv/bin/ffagent leagues          # normalized view of every configured league
.venv/bin/ffagent leagues --all    # every roster, not just yours
.venv/bin/ffagent run lineup --dry-run           # what it would propose, no questions asked
.venv/bin/ffagent run lineup                     # review each proposal, get a checklist
.venv/bin/ffagent run lineup --league "Name" --again   # redo one league this week
.venv/bin/ffagent run injury                     # game day: swaps for Out/Doubtful starters, status changes
.venv/bin/ffagent run injury --watch --interval 15   # keep checking until the day's last kickoff
.venv/bin/ffagent run waivers                    # Tuesday: claims with drops and bids, by rest-of-season value
.venv/bin/ffagent run waivers --no-llm           # same, deterministic rules only (no advise node)
.venv/bin/ffagent run trades                     # offers that help my lineup and a partner's, with a message to send
.venv/bin/ffagent run audit                      # every other team's lineup: byes, injured starters, empty slots, notes to send
```

The advise node uses the model in `ffagent.yaml` (`llm.model`, default Claude) with its provider key
from the environment (e.g. `ANTHROPIC_API_KEY`). Without a key, or with `llm.enabled: false`, every
workflow runs on the deterministic rules alone.

Reviews are remembered per league and week in `data/ffagent.sqlite`, so re-running shows the
checklist you already approved instead of asking again.

## Deploy

`docker compose run ffagent ...` is the laptop story. For a host that is always on, or scheduled
weekly runs with roles instead of keys, `deploy/terraform` has an EC2 target, an ECS Fargate target, and
a GitHub OIDC role for key-free deploys; CI publishes the image to GHCR. See [docs/DEPLOY.md](docs/DEPLOY.md).

## Tests

```bash
.venv/bin/pytest                   # fast, offline
.venv/bin/pytest -m live           # opt-in: real Sleeper API, needs FFAGENT_LIVE_SLEEPER_USER
```

## License

MIT. See [LICENSE](LICENSE).

## Playbook

Copy `playbook/*.example.md` to `playbook/<name>.md` and write your own rules and annotated
decisions in plain language. The advise node reads them before ranking candidates and cites the
principle it applied in each rationale. For lineups, the optimizer makes the clear corrections and the
node decides only the close calls (within `lineup.judgment_margin` ppg) with your playbook; your locks,
floor-vs-ceiling threshold and tight-end rule are numbers in `ffagent.yaml` (`lineup:`) with the words here. Rules refer to league *formats* (dynasty, superflex, FAAB,
scoring), which the agent discovers from the platform, never to a specific league, so a playbook
works for anyone's leagues. Your own playbook files are git-ignored; only the templates ship.
