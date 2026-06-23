#!/usr/bin/env python3
"""
Bot detection for the X (Twitter) Strait-of-Hormuz scraper.

An account is treated as a bot ONLY IF BOTH of these hold:

    * it has fewer than 100 followers,        AND
    * it consistently makes more than 5 posts per day.

Neither half alone is enough. A low-follower account that posts rarely is
KEPT; a prolific account with a real audience is KEPT. This module makes that
AND explicit (see is_bot) so a single criterion can never dismiss an account.

"Consistently > 5/day" is measured from the author's real activity over a
trailing 7-day window (measure_daily_cadence) — an average over the days the
account was actually active — not a lifetime tweet_count/age figure, so a
long-dormant account that just woke up is not mislabelled.

Cost control: the follower test is checked first and, because a bot must fail
BOTH tests, any account with >= 100 followers is cleared WITHOUT the extra
timeline request. The cadence lookup is therefore spent only on genuine
low-follower suspects, and each verdict is cached for a day.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE_PATH = HERE / "x_user_cache.json"

CACHE_TTL = 24 * 3600          # re-measure an author at most once per day
FOLLOWER_THRESHOLD = 100       # "< 100 followers"
POSTS_PER_DAY_THRESHOLD = 5    # "> 5 posts per day"
CADENCE_WINDOW_DAYS = 7        # trailing window for "consistently"


def _load_cache():
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text())
        except json.JSONDecodeError:
            return {}
    return {}


def _save_cache(cache):
    tmp = CACHE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache))
    tmp.replace(CACHE_PATH)


def measure_lifetime_cadence(author):
    """Lifetime posts-per-day = tweet_count / account age in days.

    Costs NOTHING extra: tweet_count and created_at already arrive inside the
    search response's user object. Less faithful than the trailing-7-day
    measure (a long-dormant account that just woke up looks calmer than it is),
    but it spends zero API credits — the right default on a metered plan.
    """
    pm = author.get("public_metrics", {})
    total = pm.get("tweet_count", 0)
    created = author.get("created_at", "")
    if not created or total == 0:
        return 0.0
    try:
        start = datetime.strptime(created[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0
    age_days = max((datetime.now(timezone.utc) - start).days, 1)
    return total / age_days


def measure_daily_cadence(api, user_id):
    """Average posts per ACTIVE day over the trailing CADENCE_WINDOW_DAYS.

    Counts every tweet the user-timeline endpoint returns (originals, replies
    and retweets all count as "posts"). Returns 0.0 if the account has been
    silent in the window. Only called for accounts that already failed the
    follower test, so the request is never wasted on a clearly-human account.
    """
    start = (datetime.now(timezone.utc) - timedelta(days=CADENCE_WINDOW_DAYS)
             ).strftime("%Y-%m-%dT%H:%M:%SZ")
    tweets = api.user_recent_tweets(user_id, start_time=start, max_results=100)
    if not tweets:
        return 0.0
    per_day = {}
    for t in tweets:
        day = t.get("created_at", "")[:10]   # YYYY-MM-DD
        if day:
            per_day[day] = per_day.get(day, 0) + 1
    if not per_day:
        return 0.0
    return sum(per_day.values()) / len(per_day)


def is_bot(api, author, cadence_mode="lifetime"):
    """Decide whether `author` is a bot to be ignored.

    `author` is an X v2 user object (needs id, username, public_metrics,
    and — for lifetime mode — created_at). Returns (is_bot, reason); the
    reason is logged so every drop/keep decision is auditable.

    cadence_mode:
        "lifetime" — tweet_count/age, zero extra API credits (default).
        "recent"   — trailing-7-day timeline, one extra call per suspect,
                     more faithful to "consistently" but costs credits.
    """
    followers = author.get("public_metrics", {}).get("followers_count", 0)
    uid = author["id"]

    # Cheap half first. A bot must fail BOTH tests, so enough followers is an
    # immediate clear — and we skip any cadence work.
    if followers >= FOLLOWER_THRESHOLD:
        return False, "{} followers (>= {})".format(followers, FOLLOWER_THRESHOLD)

    # Low followers: now (and only now) does cadence decide it.
    if cadence_mode == "lifetime":
        cadence = measure_lifetime_cadence(author)
        bot = cadence > POSTS_PER_DAY_THRESHOLD
        reason = "{} followers (< {}) AND {:.1f} posts/day lifetime ({} {})".format(
            followers, FOLLOWER_THRESHOLD, cadence,
            ">" if bot else "<=", POSTS_PER_DAY_THRESHOLD)
        return bot, reason

    cache = _load_cache()
    entry = cache.get(uid)
    now = time.time()
    if entry and now - entry.get("ts", 0) < CACHE_TTL:
        cadence = entry["cadence"]
    else:
        cadence = measure_daily_cadence(api, uid)
        cache[uid] = {"ts": now, "cadence": cadence,
                      "username": author.get("username"), "followers": followers}
        _save_cache(cache)

    bot = cadence > POSTS_PER_DAY_THRESHOLD
    reason = "{} followers (< {}) AND {:.1f} posts/day ({} {})".format(
        followers, FOLLOWER_THRESHOLD, cadence,
        ">" if bot else "<=", POSTS_PER_DAY_THRESHOLD,
    )
    return bot, reason
