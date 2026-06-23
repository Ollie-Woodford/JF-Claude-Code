#!/usr/bin/env python3
"""
Recovery monitor for the aisstream.io outage (GitHub issue #23).

Every CHECK_INTERVAL seconds, opens ONE short-lived connection and waits a
little while for any AIS message. As long as the feed is down it logs the
attempt and sleeps. The instant a message arrives it records recovery and
exits 0 — which is the signal to start the real collector.

Single connection at a time (never concurrent) to respect aisstream's
one-connection-per-key rule. Run in the background:

    python3 ais_monitor.py
"""

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
KEY = (HERE / "aisstream.key").read_text().strip()

CHECK_INTERVAL = 600      # seconds between checks (10 min)
LISTEN_SECONDS = 25       # how long to wait for data each check
MAX_HOURS = 12            # give up (exit 2) after this long
LOG_PATH = HERE / "ais_monitor.log"
RECOVERED_PATH = HERE / "ais_RECOVERED.flag"

# Whole-world subscription = most sensitive detector of "is the feed alive at all"
SUB = {"APIKey": KEY, "BoundingBoxes": [[[-90.0, -180.0], [90.0, 180.0]]]}


def log(msg):
    line = "{}  {}".format(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"), msg)
    print(line, flush=True)
    with LOG_PATH.open("a") as f:
        f.write(line + "\n")


async def check_once():
    """Return a sample message string if data flows, else None."""
    try:
        async with websockets.connect(
            "wss://stream.aisstream.io/v0/stream", ping_interval=20, open_timeout=15
        ) as ws:
            await ws.send(json.dumps(SUB))
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=LISTEN_SECONDS)
                return raw
            except asyncio.TimeoutError:
                return None
    except Exception as e:
        log("  (connection error: {}: {})".format(type(e).__name__, str(e)[:120]))
        return None


def main():
    deadline = time.time() + MAX_HOURS * 3600
    attempt = 0
    log("Monitor started. Checking every {}s for up to {}h.".format(CHECK_INTERVAL, MAX_HOURS))
    while time.time() < deadline:
        attempt += 1
        sample = asyncio.run(check_once())
        if sample:
            log("RECOVERED on attempt #{}. First message: {}".format(attempt, sample[:160]))
            RECOVERED_PATH.write_text(
                "Recovered at {}\n{}\n".format(datetime.now(timezone.utc).isoformat(), sample[:500])
            )
            sys.exit(0)
        log("attempt #{}: still no data (feed down). Next check in {}s.".format(attempt, CHECK_INTERVAL))
        time.sleep(CHECK_INTERVAL)
    log("Gave up after {}h with no recovery.".format(MAX_HOURS))
    sys.exit(2)


if __name__ == "__main__":
    main()
