#!/usr/bin/env python3
"""
AIS live collector for the Strait of Hormuz (via aisstream.io).

Connects to the aisstream.io WebSocket, subscribes to a bounding box around
the Strait of Hormuz, and continuously records vessel data to two files:

  - ais_hormuz_feed.jsonl   append-only log of every message (full history)
  - ais_hormuz_latest.csv   one row per vessel, overwritten with newest fix

Usage:
    export AISSTREAM_API_KEY="your-key-here"      # or put it in aisstream.key
    python3 ais_collector.py

Stop with Ctrl-C. Safe to leave running in the background.
"""

import asyncio
import csv
import json
import os
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

import websockets

# --- Configuration ----------------------------------------------------------

HERE = Path(__file__).resolve().parent

# Strait of Hormuz + approaches (Persian Gulf side and Gulf of Oman side).
# Box corners are [latitude, longitude]; widen/narrow as you like.
HORMUZ_BOX = [[24.0, 54.0], [27.5, 58.0]]

FEED_PATH = HERE / "ais_hormuz_feed.jsonl"
LATEST_PATH = HERE / "ais_hormuz_latest.csv"

WS_URL = "wss://stream.aisstream.io/v0/stream"

# In-memory map of MMSI -> latest known fields (merged from position + static msgs)
vessels = {}

LATEST_FIELDS = [
    "mmsi", "ship_name", "ship_type", "lat", "lon",
    "sog_knots", "cog_deg", "heading_deg", "nav_status",
    "destination", "last_update_utc",
]


def load_api_key():
    key = os.environ.get("AISSTREAM_API_KEY", "").strip()
    if key:
        return key
    key_file = HERE / "aisstream.key"
    if key_file.exists():
        return key_file.read_text().strip()
    sys.exit(
        "No API key found. Set AISSTREAM_API_KEY env var or create a file "
        f"'{key_file.name}' containing your aisstream.io key."
    )


def write_latest_csv():
    """Overwrite the snapshot CSV with current state of all seen vessels."""
    rows = sorted(vessels.values(), key=lambda v: v.get("mmsi", 0))
    tmp = LATEST_PATH.with_suffix(".csv.tmp")
    with tmp.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LATEST_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in LATEST_FIELDS})
    tmp.replace(LATEST_PATH)


def handle_message(raw):
    """Parse one incoming AIS message and update state."""
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError:
        return

    mtype = msg.get("MessageType")
    meta = msg.get("MetaData", {})
    mmsi = meta.get("MMSI")
    if mmsi is None:
        return

    v = vessels.setdefault(mmsi, {"mmsi": mmsi})
    v["last_update_utc"] = meta.get("time_utc") or datetime.now(timezone.utc).isoformat()
    name = (meta.get("ShipName") or "").strip()
    if name:
        v["ship_name"] = name

    body = msg.get("Message", {})

    if mtype == "PositionReport":
        pr = body.get("PositionReport", {})
        v["lat"] = pr.get("Latitude", meta.get("latitude"))
        v["lon"] = pr.get("Longitude", meta.get("longitude"))
        v["sog_knots"] = pr.get("Sog")
        v["cog_deg"] = pr.get("Cog")
        hdg = pr.get("TrueHeading")
        v["heading_deg"] = hdg if hdg not in (511, None) else ""
        v["nav_status"] = pr.get("NavigationalStatus")

    elif mtype == "ShipStaticData":
        sd = body.get("ShipStaticData", {})
        v["ship_type"] = sd.get("Type")
        dest = (sd.get("Destination") or "").strip()
        if dest:
            v["destination"] = dest

    # Append raw message to the history log (one JSON object per line).
    with FEED_PATH.open("a") as f:
        f.write(json.dumps(msg, separators=(",", ":")) + "\n")


async def run():
    api_key = load_api_key()
    subscribe = {
        "APIKey": api_key,
        "BoundingBoxes": [HORMUZ_BOX],
        "FilterMessageTypes": ["PositionReport", "ShipStaticData"],
    }

    backoff = 1
    msg_count = 0
    while True:
        try:
            async with websockets.connect(WS_URL, ping_interval=20) as ws:
                await ws.send(json.dumps(subscribe))
                print(f"Connected. Watching Hormuz box {HORMUZ_BOX}.")
                print(f"Logging to {FEED_PATH.name} and {LATEST_PATH.name}. Ctrl-C to stop.")
                backoff = 1  # reset after a successful connection
                async for raw in ws:
                    handle_message(raw)
                    msg_count += 1
                    # Refresh the snapshot CSV every 25 messages.
                    if msg_count % 25 == 0:
                        write_latest_csv()
        except (websockets.ConnectionClosed, OSError) as e:
            write_latest_csv()
            print(f"Connection lost ({e}). Reconnecting in {backoff}s...", file=sys.stderr)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)


def main():
    # Graceful shutdown that flushes the snapshot one last time.
    def _bye(*_):
        write_latest_csv()
        print(f"\nStopped. {len(vessels)} vessels recorded in {LATEST_PATH.name}.")
        sys.exit(0)

    signal.signal(signal.SIGINT, _bye)
    signal.signal(signal.SIGTERM, _bye)
    asyncio.run(run())


if __name__ == "__main__":
    main()
