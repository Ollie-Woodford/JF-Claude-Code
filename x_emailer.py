#!/usr/bin/env python3
"""
Email digest sender for the X Strait-of-Hormuz scraper.

Sends via Gmail SMTP over SSL (smtp.gmail.com:465) using a Google App Password
stored in the gitignored x_smtp.key file:

    {"address": "you@gmail.com", "app_password": "xxxx xxxx xxxx xxxx"}

Each call emails the NEW posts from one collector run, grouped by source
leaning so the spin balance is visible at a glance. If there are no posts it
sends nothing — no empty alerts.

Can be run standalone to send a test message:

    python3 x_emailer.py --test
"""

from __future__ import annotations

import json
import smtplib
import ssl
import sys
from collections import defaultdict
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
SMTP_KEY = HERE / "x_smtp.key"
PENDING_PATH = HERE / "x_pending.json"
DIGEST_PATH = HERE / "x_digest_latest.html"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def recipient():
    """Who the brief is emailed to. Account-specific, so it lives in the
    gitignored x_smtp.key (`recipient` field). Falls back to the sending
    address (send-to-self) so a fresh setup works without extra config."""
    data = json.loads(SMTP_KEY.read_text())
    return data.get("recipient", data["address"])

# Human labels for the neutral leaning tags used in x_sources.json.
LEANING_LABEL = {
    "iran-aligned": "Iran-aligned",
    "israel-aligned": "Israel-aligned",
    "israel-sentiment": "Israeli sentiment",
    "western-msm": "Western media",
    "osint": "OSINT",
    "analyst-ais": "Analyst / AIS",
    "analyst-markets": "Analyst / markets",
    "open-web": "Open web (unlisted)",
}


def _creds():
    data = json.loads(SMTP_KEY.read_text())
    # Gmail accepts the app password with or without spaces; strip to be safe.
    return data["address"], data["app_password"].replace(" ", "")


def _fmt_count_line(posts):
    by = defaultdict(int)
    for p in posts:
        by[p.get("leaning", "open-web")] += 1
    parts = ["{} {}".format(n, LEANING_LABEL.get(k, k)) for k, n in sorted(by.items())]
    return " · ".join(parts)


def _age_label(p):
    a = p.get("age_min", 0)
    if a < 60:
        return "{:.0f}m ago".format(a)
    if a < 1440:
        return "{:.1f}h ago".format(a / 60.0)
    return "{:.0f}d ago".format(a / 1440.0)


def render_html(posts, ts_label):
    # Posts arrive newest-first (recency is the primary axis). We keep that
    # order — a flat timeline, cutting-edge at the top — and show each post's
    # leaning inline so the narrative balance is still visible.
    high = [p for p in posts if p.get("high_signal")]
    balance = _fmt_count_line(posts)
    out = []
    out.append('<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
               'max-width:680px;margin:auto;color:#111;">')
    out.append('<h2 style="margin:0 0 2px;">Strait of Hormuz — live X update</h2>')
    out.append('<div style="color:#666;font-size:13px;margin-bottom:4px;">{} · '
               '{} new posts · {} high-signal · newest first</div>'.format(
                   escape(ts_label), len(posts), len(high)))
    out.append('<div style="color:#444;font-size:13px;margin-bottom:16px;">'
               'Source balance: {}</div>'.format(escape(balance) or "—"))

    for p in posts:
        flag = ' <span style="background:#ffe28a;border-radius:3px;padding:0 4px;' \
               'font-size:11px;">HIGH-SIGNAL</span>' if p.get("high_signal") else ""
        seed = ' · <span style="color:#0a7;">seed source</span>' if p.get("is_seed") else ""
        who = ("<b>{}</b> ".format(escape(p["author_name"])) if p.get("author_name") else "")
        out.append('<div style="margin:0 0 14px;padding:10px 12px;background:#fafafa;'
                   'border:1px solid #eee;border-radius:6px;">')
        out.append('<div style="font-size:13px;color:#333;">'
                   '{}<span style="color:#888;">@{}</span> · '
                   '<span style="color:#b15;">{}</span>{}{}</div>'.format(
                       who, escape(p.get("author_handle", "")),
                       escape(LEANING_LABEL.get(p.get("leaning"), p.get("leaning", ""))), seed, flag))
        out.append('<div style="font-size:15px;margin:6px 0;white-space:pre-wrap;">{}</div>'.format(
            escape(p.get("text", ""))))
        out.append('<div style="font-size:12px;color:#888;"><b>{}</b> · ♥ {} · ↻ {} · '
                   '{:.1f}/min · <a href="{}">open on X</a> · <i>{}</i></div>'.format(
                       _age_label(p), p.get("likes", 0), p.get("retweets", 0),
                       p.get("velocity", 0), escape(p.get("url", "")), escape(p.get("why", ""))))
        out.append('</div>')

    out.append('<div style="color:#999;font-size:11px;margin-top:20px;">'
               'Ordered newest-first; "/min" is engagement velocity (a fast-rise signal, '
               'not a freshness penalty). Leaning tags are source-bias labels, not accuracy '
               'judgements.</div>')
    out.append('</div>')
    return "\n".join(out)


def render_text(posts, ts_label):
    lines = ["Strait of Hormuz — live X update (newest first)",
             "{} | {} new posts | balance: {}".format(ts_label, len(posts), _fmt_count_line(posts)),
             ""]
    for p in posts:
        tag = "[HIGH] " if p.get("high_signal") else ""
        who = (p.get("author_name") + " " if p.get("author_name") else "")
        lines.append("{}{}@{} [{}] · {}".format(
            tag, who, p.get("author_handle", ""), p.get("leaning", ""), _age_label(p)))
        lines.append("  " + p.get("text", "").replace("\n", " "))
        lines.append("  {} | {}".format(p.get("url", ""), p.get("why", "")))
        lines.append("")
    return "\n".join(lines)


def send_digest(posts, ts_label):
    """Email the digest. Returns True if sent, False if suppressed (no posts)."""
    if not posts:
        return False

    html = render_html(posts, ts_label)
    DIGEST_PATH.write_text(html)   # keep the latest "live form" on disk too

    address, app_password = _creds()
    high = sum(1 for p in posts if p.get("high_signal"))
    subject = "Hormuz update — {} new posts, {} high-signal ({})".format(
        len(posts), high, ts_label)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = address
    rcpt = recipient()
    msg["To"] = rcpt
    msg.attach(MIMEText(render_text(posts, ts_label), "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=30) as s:
        s.login(address, app_password)
        s.sendmail(address, [rcpt], msg.as_string())
    return True


def render_brief_html(brief_text, posts, ts_label):
    """The analyst brief on top; a compact, clickable source list underneath."""
    out = []
    out.append('<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
               'max-width:680px;margin:auto;color:#111;">')
    out.append('<h2 style="margin:0 0 2px;">Strait of Hormuz — intelligence brief</h2>')
    out.append('<div style="color:#666;font-size:13px;margin-bottom:14px;">{} · '
               'synthesized from {} new posts + live AIS</div>'.format(
                   escape(ts_label), len(posts)))
    # The brief is plain text with labelled sections; preserve its line breaks and
    # bold the SECTION: headers without a fragile markdown parser.
    body = escape(brief_text)
    for label in ("SITUATION:", "ASSESSED LIKELY TRUE", "CONTESTED / NARRATIVE GAP:",
                  "UNVERIFIED / LIKELY SPIN:", "WATCH:"):
        body = body.replace(escape(label), "<b>" + escape(label) + "</b>")
    out.append('<div style="font-size:15px;line-height:1.5;white-space:pre-wrap;'
               'background:#fafafa;border:1px solid #eee;border-radius:6px;'
               'padding:14px 16px;">{}</div>'.format(body))

    out.append('<h3 style="margin:18px 0 8px;border-bottom:1px solid #ddd;'
               'padding-bottom:4px;">Sources ({})</h3>'.format(len(posts)))
    out.append('<div style="font-size:12px;color:#555;line-height:1.7;">')
    for p in posts:
        out.append('@{} <span style="color:#b15;">{}</span> · '
                   '<a href="{}">post</a><br>'.format(
                       escape(p.get("author_handle", "?")),
                       escape(LEANING_LABEL.get(p.get("leaning"), p.get("leaning", ""))),
                       escape(p.get("url", ""))))
    out.append('</div>')
    out.append('<div style="color:#999;font-size:11px;margin-top:16px;">'
               'Analysis is an automated assessment, not ground truth. AIS = live ship '
               'positions; leaning tags are source-bias labels.</div>')
    out.append('</div>')
    return "\n".join(out)


def send_brief(brief_text, posts, ts_label):
    """Email the synthesized brief. Returns True if sent, False if suppressed."""
    if not brief_text or not posts:
        return False
    html = render_brief_html(brief_text, posts, ts_label)
    DIGEST_PATH.write_text(html)

    address, app_password = _creds()
    subject = "Hormuz brief — {} ({} sources)".format(ts_label, len(posts))
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = address
    rcpt = recipient()
    msg["To"] = rcpt
    text_body = brief_text + "\n\nSources:\n" + "\n".join(
        "@{} [{}] {}".format(p.get("author_handle", "?"), p.get("leaning", ""), p.get("url", ""))
        for p in posts)
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=30) as s:
        s.login(address, app_password)
        s.sendmail(address, [rcpt], msg.as_string())
    return True


def _send_raw(subject, body_text):
    address, app_password = _creds()
    msg = MIMEText(body_text, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = address
    rcpt = recipient()
    msg["To"] = rcpt
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=30) as s:
        s.login(address, app_password)
        s.sendmail(address, [rcpt], msg.as_string())


def send_brief_file(brief_path):
    """Email the brief in `brief_path`, pulling the source posts from x_pending.json.

    This is the entrypoint the scheduled Claude routine calls after it has
    written the brief: `python3 x_emailer.py --send-brief x_brief.md`.
    """
    pending = json.loads(PENDING_PATH.read_text())
    brief = Path(brief_path).read_text().strip()
    sent = send_brief(brief, pending.get("posts", []), pending.get("ts_label", ""))
    print("brief emailed to {}".format(recipient()) if sent else "nothing to send")
    return sent


if __name__ == "__main__":
    if "--test" in sys.argv:
        _send_raw("Hormuz X scraper — test email",
                  "If you're reading this, Gmail SMTP sending works. "
                  "Live Hormuz briefs will arrive here when there are new posts.")
        print("Test email sent to", recipient())
    elif "--send-brief" in sys.argv:
        send_brief_file(sys.argv[sys.argv.index("--send-brief") + 1])
    else:
        print("Usage: x_emailer.py --test | --send-brief <brief_file>")
