# JF Claude Code — AIS Ship Tracking

Tools for pulling live AIS (Automatic Identification System) vessel data
directly from an API, so ship positions can be analysed programmatically
instead of through a website map. Built around the free
[aisstream.io](https://aisstream.io) real-time WebSocket feed, focused on the
**Strait of Hormuz**, but the bounding box is trivially changeable.

## What's here

| File | Purpose |
|------|---------|
| `ais_collector.py` | Connects to aisstream.io, subscribes to a Hormuz bounding box, and continuously records vessels to `ais_hormuz_feed.jsonl` (full history) and `ais_hormuz_latest.csv` (one row per vessel, newest fix). |
| `ais_monitor.py` | Recovery watchdog. Re-tests the feed on an interval and exits the moment data starts flowing — useful when aisstream is mid-outage. |

## Setup

1. **Get a free API key** at <https://aisstream.io> → *Your Account* → *Create API Key*.
   No credit card, no credits to buy — the free tier streams unlimited AIS
   (one connection per key at a time).

2. **Provide the key** to the scripts, either way:

   ```bash
   # Option A: a key file next to the scripts (git-ignored)
   echo "YOUR_KEY_HERE" > aisstream.key
   chmod 600 aisstream.key

   # Option B: an environment variable
   export AISSTREAM_API_KEY="YOUR_KEY_HERE"
   ```

3. **Install the one dependency:**

   ```bash
   python3 -m pip install --user websockets
   ```

## Usage

```bash
# Start the live collector (Ctrl-C to stop; safe to leave running)
python3 ais_collector.py

# Or, if aisstream is having an outage, watch for it to come back:
python3 ais_monitor.py
```

The collector writes two files as it runs:

- **`ais_hormuz_latest.csv`** — `mmsi, ship_name, ship_type, lat, lon, sog_knots,
  cog_deg, heading_deg, nav_status, destination, last_update_utc`
- **`ais_hormuz_feed.jsonl`** — append-only log of every raw message, for
  track reconstruction / time-series analysis.

## Changing the area

Edit `HORMUZ_BOX` near the top of `ais_collector.py`. Corners are
`[latitude, longitude]`; order doesn't matter:

```python
HORMUZ_BOX = [[24.0, 54.0], [27.5, 58.0]]  # Strait of Hormuz + approaches
```

## Notes

- **One connection per API key.** Don't run the collector and monitor against
  the same key simultaneously — aisstream throttles concurrent connections.
- **`aisstream.key` is git-ignored** and must never be committed.
- aisstream.io is a free, volunteer-run service; outages happen with no SLA.
  For guaranteed uptime, a paid REST provider (e.g. Datalastic, MarineTraffic)
  is the fallback.

---

# X (Twitter) scraper — Hormuz live updates

Scrapes on-topic Strait-of-Hormuz posts from the X API v2, has Claude
**synthesize them into an intelligence brief** (cross-checked against the live
AIS ship data), and emails that brief to the configured `recipient` (in
`x_smtp.key`) every 30 minutes. It does not forward raw posts — it aggregates, separates
corroborated developments from single-source spin, and reconciles the competing
narratives (Iran under-reporting, US over-reporting) against real vessel
movement.

| File | Purpose |
|------|---------|
| `x_collector.py` | Collect step: one X search, scores, writes the feed + `x_pending.json`. Exit 0 = new posts, 10 = none. |
| `x_brief_instructions.md` | The analyst spec the scheduled Claude routine follows to write `x_brief.md`. |
| `x_emailer.py` | `--send-brief x_brief.md` emails the brief (pulling sources from `x_pending.json`); `--test` sends a test mail. |
| `x_sources.json` | Seed accounts (tagged by leaning), keyword set, `max_results`, `analyst_model`. |
| `x_botfilter.py` | Follower/cadence bot test — **dormant** in the current cost profile (needs author reads); kept for if you re-enable them. |

## The analyst brief (runs on the Max subscription, not the API)

A **scheduled Claude routine** (`hormuz-x-brief`, every 30 min, Opus 4.8 on the
Max plan — no Anthropic API key, no API token cost) drives each cycle:

1. `python3 x_collector.py` → new posts + live AIS summary into `x_pending.json`.
2. If there are new posts, Claude reads `x_pending.json`, follows
   `x_brief_instructions.md`, and writes `x_brief.md` — sections SITUATION /
   ASSESSED LIKELY TRUE (with confidence) / CONTESTED — NARRATIVE GAP /
   UNVERIFIED — LIKELY SPIN / WATCH.
3. `python3 x_emailer.py --send-brief x_brief.md` emails it (with a clickable
   source list appended).

Manage the routine in the app's **Scheduled** sidebar. It runs only while the
desktop app is open; if the app was closed when a run was due, it fires on next
launch.

## Cost profile — "rock-bottom"

To stay cheap on X's per-resource billing, the collector runs **one** search per
cycle and does **no per-post author reads**, so the only billable resource is
**Posts: Read ($0.005 each)**. `max_results` (in `x_sources.json`) is the main
cost dial. Seed handles are resolved to IDs **once** (~$0.08, cached forever) so
seed posts are still tagged and boosted at no recurring cost. Rough worst-case:
`max_results=25` × 48 runs/day ≈ **$6/day**.

## Ranking — recency first

Posts are ordered **newest-first** — cutting-edge intel at the top. Importance
is scored from free, post-local signals only: strong-keyword matches, AIS
ship-name cross-references (against `ais_hormuz_latest.csv`), a seed-source
boost, and an **engagement velocity** bonus = `(likes+RTs+replies) ÷ minutes
since posted`. Velocity is a fast-rise *bonus*, never a penalty, so a fresh
post with no likes yet is never demoted for being new.

There is **no follower-based bot filter** in this profile (follower counts need
paid author reads). To re-enable it, add author reads back to the search and
call `x_botfilter` — see its docstring.

## Secrets (git-ignored — never commit)

- `x_api.key` — X API v2 Bearer token. **Stored verbatim**; X tokens contain
  literal `%2B`/`%3D`, so the token is NOT URL-decoded.
- `x_smtp.key` — `{"address": "...", "app_password": "...", "recipient": "..."}`.
  `address`/`app_password` are the Gmail sending account; `recipient` is who the
  brief goes to (defaults to `address` — send-to-self — if omitted). **All
  account-specific values live here**, not in the committed code.

## Porting to another account / machine

The committed code is generic. Everything account-specific is intentionally
**not** in git, so a clone won't run until you recreate it on the new side:

1. `git clone` the repo into the new working directory.
2. Create `x_api.key` with the **new** X API bearer token.
3. Create `x_smtp.key` with the new Gmail `address` + `app_password` and the new
   `recipient` email. `chmod 600` both key files.
4. Recreate the scheduled task on the new Claude account (it is **not** in the
   repo — it lives in `~/.claude/scheduled-tasks/`): use the `/schedule` skill,
   pointing it at the new clone's absolute path.
5. (If fully migrating) disable the old account's scheduled task and **revoke
   the old X token and old Gmail app password** so they aren't left live.

## The bot filter (dormant — `x_botfilter.py`)

The original spec: ignore an account **only if both** hold — neither alone is
enough — `followers_count < 100` **and** `> 5 posts/day`. Implementing this
needs each post's author followers, i.e. paid author reads, so it is **off** in
the rock-bottom profile. The module is kept intact for when author reads are
re-enabled; `is_bot()` supports a `lifetime` (free, `tweet_count/age`) or
`recent` (trailing-7-day) cadence measure. Seed accounts always skip it.

## The routine (scheduled Claude task)

A scheduled task `hormuz-x-brief` (cron `7,37 * * * *` → every 30 min) runs the
collect → brief → email cycle as a Claude session on the **Max subscription**.
Manage it from the app's **Scheduled** sidebar (pause / run-now / edit), or via
the task file at `~/.claude/scheduled-tasks/hormuz-x-brief/SKILL.md`. There is
no launchd job and no Anthropic API key — the brief is written by Claude itself.

To run a cycle manually:

```bash
python3 x_collector.py            # collect → x_pending.json (exit 10 if nothing new)
#   ...have Claude write x_brief.md per x_brief_instructions.md...
python3 x_emailer.py --send-brief x_brief.md
tail -f x_scraper.log             # collector log
```

## Cost note — the X API is credit-metered

`/tweets/search/recent` consumes X account credits ($0.005/post). If
`x_scraper.log` shows `402 CreditsDepleted`, the X plan is out of credits — the
collector writes nothing and exits 10, so the routine simply skips that cycle
until the credits are topped up. (The brief itself is free — it runs on your Max
plan, not the API.)
