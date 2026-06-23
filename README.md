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
