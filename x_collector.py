#!/usr/bin/env python3
"""
X (Twitter) scraper for live Strait-of-Hormuz developments.

COST PROFILE: "rock-bottom" (Bundle C). One search query per run, NO per-post
author reads, so the only billable resource is Posts: Read ($0.005 each). Seed
handles are resolved to IDs ONCE (cached forever in x_state.json) so seed posts
can still be tagged by leaning and boosted, at no recurring cost.

One run (fired every ~30 min by launchd):

  1. ONE recent-search over the Hormuz keyword set (no author expansion).
  2. Dedupe against the last run via a since_id cursor.
  3. Score each post from FREE, post-local signals only:
       - relevance: strong keywords + AIS ship-name cross-reference
       - seed boost: author_id matches a cached seed account
       - velocity bonus: (likes+RTs+replies) / minutes-since-posted, capped,
         never a penalty — so a brand-new post is never demoted for being new.
  4. ORDER newest-first (recency is the primary axis — cutting-edge at the top).
  5. Append to x_hormuz_feed.jsonl and email the new posts.

There is no follower-based bot filter in this profile (it needs author reads).
Switch back to that by setting "include_author_reads": true in x_sources.json,
which re-enables x_botfilter.

Secrets (gitignored):
    x_api.key   — X API v2 Bearer token (stored verbatim; %2B/%3D are literal)
    x_smtp.key  — Gmail address + app password (used by x_emailer)

Usage:
    python3 x_collector.py            # one collection + email cycle
    python3 x_collector.py --dry-run  # collect + print, do NOT email
"""

from __future__ import annotations

import csv
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


HERE = Path(__file__).resolve().parent
API_KEY_FILE = HERE / "x_api.key"
SOURCES_FILE = HERE / "x_sources.json"
STATE_FILE = HERE / "x_state.json"
FEED_PATH = HERE / "x_hormuz_feed.jsonl"
PENDING_PATH = HERE / "x_pending.json"
AIS_LATEST = HERE / "ais_hormuz_latest.csv"
LOG_PATH = HERE / "x_scraper.log"

API_BASE = "https://api.twitter.com/2"

DEFAULT_MAX_RESULTS = 25       # posts pulled per run (the main cost dial)
HIGH_SIGNAL_SCORE = 4          # score at/above which a post is flagged high-signal
INCLUDE_SCORE = 1              # minimum score for a post to make the digest
VELOCITY_CAP = 3.0             # max velocity bonus (3 interactions/min ≈ viral)


# --- small helpers ----------------------------------------------------------

def log(msg):
    line = "{}  {}".format(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"), msg)
    print(line, flush=True)
    with LOG_PATH.open("a") as f:
        f.write(line + "\n")


def load_bearer():
    # Use the token exactly as stored. X bearer tokens legitimately contain
    # percent signs (%2B, %3D are part of the token, NOT URL-encoding) — they
    # must be sent verbatim, so we deliberately do not unquote.
    return API_KEY_FILE.read_text().strip()


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {"topic_since_id": None, "seed_ids": None, "last_run": None}


def save_state(state):
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_FILE)


def load_ship_names():
    """Lowercased vessel names from the live AIS snapshot, for cross-referencing."""
    names = set()
    if AIS_LATEST.exists():
        try:
            with AIS_LATEST.open(newline="") as f:
                for row in csv.DictReader(f):
                    n = (row.get("ship_name") or "").strip().lower()
                    if len(n) >= 4:        # skip blanks / very short noise
                        names.add(n)
        except Exception as e:
            log("  (could not read AIS snapshot: {})".format(e))
    return names


def build_ais_summary():
    """A short ground-truth summary of live vessel traffic for the analyst."""
    if not AIS_LATEST.exists():
        return "No AIS snapshot available (collector not running)."
    try:
        rows = list(csv.DictReader(AIS_LATEST.open(newline="")))
    except Exception as e:
        return "AIS snapshot unreadable: {}".format(e)
    if not rows:
        return "AIS snapshot present but empty."

    def is_moving(r):
        try:
            return float(r.get("sog_knots") or 0) > 1.0
        except ValueError:
            return False

    moving = [r for r in rows if is_moving(r)]
    samples = []
    for r in rows[:12]:
        name = (r.get("ship_name") or "?").strip()
        dest = (r.get("destination") or "").strip()
        sog = r.get("sog_knots") or "?"
        samples.append("{} (sog {}{})".format(name, sog, ", ->" + dest if dest else ""))
    return ("{} vessels currently tracked in the Hormuz box, {} under way (SOG>1kn). "
            "Sample: {}.".format(len(rows), len(moving), "; ".join(samples)))


def parse_ts(ts):
    """X timestamps look like 2026-06-23T11:55:25.000Z."""
    if not ts:
        return None
    try:
        return datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def age_minutes(ts, now):
    t = parse_ts(ts)
    if not t:
        return 1e9
    return max((now - t).total_seconds() / 60.0, 0.0)


# --- X API client -----------------------------------------------------------

class XApiError(Exception):
    def __init__(self, code, body):
        self.code = code
        self.body = body
        super().__init__("HTTP {}: {}".format(code, body))


class XClient:
    def __init__(self, bearer):
        self.bearer = bearer

    def _get(self, path, params):
        url = "{}{}?{}".format(API_BASE, path, urllib.parse.urlencode(params))
        req = urllib.request.Request(
            url, headers={"Authorization": "Bearer " + self.bearer,
                          "User-Agent": "hormuz-x-scraper/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise XApiError(e.code, e.read().decode()[:400])

    def search_recent(self, query, since_id=None, max_results=DEFAULT_MAX_RESULTS):
        # No expansions / user.fields => zero "User: Read" charges. We only get
        # author_id (numeric) per post, which is all the seed match needs.
        params = {
            "query": query,
            "max_results": max_results,
            "tweet.fields": "created_at,public_metrics,author_id,lang",
        }
        if since_id:
            params["since_id"] = since_id
        data = self._get("/tweets/search/recent", params)
        return data.get("data", []), data.get("meta", {}).get("newest_id")

    def users_by(self, handles):
        # Used ONCE to resolve seed handles to IDs (then cached forever).
        params = {"usernames": ",".join(handles), "user.fields": "username,name"}
        return self._get("/users/by", params).get("data", [])


# --- query building ---------------------------------------------------------

def build_topic_query(keywords):
    terms = " OR ".join('"{}"'.format(k) if " " in k else k for k in keywords)
    return "({}) -is:retweet -is:reply".format(terms)


def resolve_seed_ids(api, seeds, state):
    """Map author_id -> {handle, leaning, name} for the seed accounts.

    Resolved once and cached in state['seed_ids']; X user IDs are immutable, so
    this is a one-time ~8-read cost (~$0.08) and free thereafter.
    """
    if state.get("seed_ids"):
        return state["seed_ids"]
    try:
        users = api.users_by([s["handle"] for s in seeds])
    except XApiError as e:
        log("seed-ID resolution failed {}".format(e))
        _explain_api_error(e)
        return {}
    by_handle = {u["username"].lower(): u for u in users}
    mapping = {}
    for s in seeds:
        u = by_handle.get(s["handle"].lower())
        if u:
            mapping[u["id"]] = {"handle": u["username"],
                                "leaning": s["leaning"],
                                "name": u.get("name", s["name"])}
        else:
            log("  seed handle did not resolve: @{} — fix it in x_sources.json".format(s["handle"]))
    state["seed_ids"] = mapping
    log("resolved {}/{} seed handles to IDs (cached)".format(len(mapping), len(seeds)))
    return mapping


# --- relevance + recency scoring (post-local signals only, all free) --------

def score_post(tw, seed_info, strong_keywords, ship_names, now):
    text = tw.get("text", "")
    text_low = text.lower()
    score = 1
    reasons = ["on-topic"]

    for kw in strong_keywords:
        if kw.lower() in text_low:
            score += 2
            reasons.append('matches "{}"'.format(kw))
            break

    if seed_info:
        score += 2
        reasons.append("seed source ({})".format(seed_info["leaning"]))

    hit = next((n for n in ship_names if n in text_low), None)
    if hit:
        score += 3
        reasons.append('names AIS vessel "{}"'.format(hit))

    # Age-normalised engagement velocity. Free (metrics ride on the post).
    # This is a BONUS only — a brand-new 0-engagement post gets 0 here and is
    # never penalised for being fresh; recency (the sort key) keeps it on top.
    pm = tw.get("public_metrics", {})
    eng = (pm.get("like_count", 0) + pm.get("retweet_count", 0)
           + pm.get("reply_count", 0) + pm.get("quote_count", 0))
    age = age_minutes(tw.get("created_at", ""), now)
    velocity = eng / max(age, 1.0)
    if velocity >= 0.5:
        score += min(velocity, VELOCITY_CAP)
        reasons.append("velocity {:.1f}/min".format(velocity))

    return score, ", ".join(reasons), velocity, age


# --- one collection cycle ---------------------------------------------------

def collect():
    api = XClient(load_bearer())
    sources = json.loads(SOURCES_FILE.read_text())
    seeds = sources["seed_accounts"]
    keywords = sources["keywords"]
    strong = sources.get("strong_keywords", keywords)
    max_results = sources.get("max_results", DEFAULT_MAX_RESULTS)
    ship_names = load_ship_names()
    now = datetime.now(timezone.utc)

    state = load_state()
    seed_ids = resolve_seed_ids(api, seeds, state)

    topic_q = build_topic_query(keywords)
    try:
        tweets, newest = api.search_recent(topic_q, state.get("topic_since_id"), max_results)
        log("topic query returned {} tweets".format(len(tweets)))
        if newest:
            state["topic_since_id"] = newest
    except XApiError as e:
        log("TOPIC QUERY FAILED  {}".format(e))
        _explain_api_error(e)
        save_state(state)
        return []

    accepted = []
    for tw in tweets:
        seed_info = seed_ids.get(str(tw.get("author_id")))
        score, why, velocity, age = score_post(tw, seed_info, strong, ship_names, now)
        if score < INCLUDE_SCORE:
            continue
        handle = seed_info["handle"] if seed_info else None
        pm = tw.get("public_metrics", {})
        accepted.append({
            "id": tw["id"],
            # With a known seed handle we build a clean link; otherwise the
            # /i/web/ form redirects to the post from the ID alone.
            "url": ("https://x.com/{}/status/{}".format(handle, tw["id"]) if handle
                    else "https://x.com/i/web/status/{}".format(tw["id"])),
            "created_at": tw.get("created_at", ""),
            "age_min": round(age, 1),
            "text": tw.get("text", ""),
            "author_handle": handle or "id:{}".format(tw.get("author_id")),
            "author_name": seed_info["name"] if seed_info else "",
            "leaning": seed_info["leaning"] if seed_info else "open-web",
            "is_seed": bool(seed_info),
            "likes": pm.get("like_count", 0),
            "retweets": pm.get("retweet_count", 0),
            "velocity": round(velocity, 2),
            "score": round(score, 1),
            "high_signal": score >= HIGH_SIGNAL_SCORE,
            "why": why,
        })

    # Newest-first: recency is the primary axis ("cutting edge" at the top).
    accepted.sort(key=lambda p: p["created_at"], reverse=True)

    if accepted:
        with FEED_PATH.open("a") as f:
            for p in accepted:
                f.write(json.dumps(p, separators=(",", ":")) + "\n")

    state["last_run"] = now.isoformat()
    save_state(state)
    log("accepted {} new posts".format(len(accepted)))
    return accepted


def _explain_api_error(e):
    if e.code == 401:
        log("  -> 401 Unauthorized: the bearer token was rejected. Check x_api.key.")
    elif e.code == 402:
        log("  -> 402 CreditsDepleted: your X API plan is out of credits. Add credits / "
            "upgrade the plan, or lower the run frequency. No calls will succeed until then.")
    elif e.code == 403:
        log("  -> 403 Forbidden: your API access tier likely can't use recent search. "
            "Basic tier or above is required for /tweets/search/recent.")
    elif e.code == 429:
        log("  -> 429 Rate limited: backing off until the next scheduled run.")


def main():
    """Collect-only: gather new posts + AIS ground truth into x_pending.json.

    The brief itself is written by the scheduled Claude routine (Opus 4.8 on
    the Max subscription, not the API) and emailed via x_emailer --send-brief.
    Exit codes let the routine skip the analysis/email step when nothing is new:
        0  -> new posts written to x_pending.json
        10 -> no new posts (nothing to brief)
    """
    dry = "--dry-run" in sys.argv
    posts = collect()
    ts_label = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    if dry:
        for p in posts:
            print("- [{}] {:>4.0f}m old @{} ({}): {}".format(
                p["score"], p["age_min"], p["author_handle"], p["leaning"],
                p["text"][:110].replace("\n", " ")))
        print("\n(dry run — {} posts, nothing written)".format(len(posts)))
        return

    if not posts:
        # Clear any stale pending batch so it can't be re-briefed.
        if PENDING_PATH.exists():
            PENDING_PATH.unlink()
        log("no new posts — nothing to brief")
        sys.exit(10)

    pending = {"ts_label": ts_label, "ais_summary": build_ais_summary(), "posts": posts}
    tmp = PENDING_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pending, indent=2))
    tmp.replace(PENDING_PATH)
    log("wrote {} posts + AIS summary to x_pending.json for the brief".format(len(posts)))


if __name__ == "__main__":
    main()
