"""Watches public filing feeds (RSS/Atom, SEBI by default) for new money events.

poll()          reads every feed, keeps items that look like an IPO, buyback or acquisition filing,
                stores new ones in cache/watch.sqlite and posts one alert for them.
analyze_item()  runs the normal pipeline on one stored item and alerts on a large "now" lead.
Plain code, no LLM, except the pipeline run itself.
"""
import logging
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET     # no external entities; Python's expat limits entity expansion
from datetime import datetime

import requests

from engine import pipeline
from engine.shared import config, report
from engine.steps import fetcher

logger = logging.getLogger(__name__)

KINDS = [
    ("buyback", re.compile(r"buy-?back", re.I)),
    ("ipo", re.compile(r"\b(ipo|initial public offer\w*|offer for sale|red herring|drhp|rhp|public issue)\b", re.I)),
    ("acquisition", re.compile(r"\b(open offer|takeover|acquisition of shares|substantial acquisition)\b", re.I)),
]
# enforcement orders often name a company "in the matter of" a takeover; those are not money events
EXCLUDE = re.compile(r"\b(order|adjudication|recovery|appeal|attachment|settlement|demand|defaulter|"
                     r"show cause|circular|consultation)\b", re.I)

def connect(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("""create table if not exists items (
        id integer primary key autoincrement, link text unique not null, title text not null,
        kind text not null, published text, feed text, found_at text not null,
        status text not null default 'new', saved_id text, note text)""")
    db.execute("create table if not exists meta (key text primary key, value text)")
    db.commit()
    return db


_db = connect(config.CACHE_DIR / "watch.sqlite")
_lock = threading.RLock()
FIELDS = ("id", "link", "title", "kind", "published", "feed", "found_at", "status", "saved_id", "note")


def classify(title, link):
    if "/enforcement/" in link or EXCLUDE.search(title):
        return None
    if "/filings/buybacks/" in link:
        return "buyback"
    return next((kind for kind, rx in KINDS if rx.search(title)), None)


def _text(el, tag, ns=""):
    found = el.find(f"{ns}{tag}")
    return " ".join((found.text or "").split()) if found is not None and found.text else ""


def parse_feed(xml_bytes):
    """[{title, link, published}] from RSS 2.0 or Atom."""
    root = ET.fromstring(xml_bytes)
    atom = "{http://www.w3.org/2005/Atom}"
    items = []
    for it in root.iter("item"):
        items.append({"title": _text(it, "title"), "link": _text(it, "link"), "published": _text(it, "pubDate")})
    for entry in root.iter(f"{atom}entry"):
        link = entry.find(f"{atom}link")
        items.append({"title": _text(entry, "title", atom), "link": (link.get("href") if link is not None else "") or "",
                      "published": _text(entry, "updated", atom) or _text(entry, "published", atom)})
    return [i for i in items if i["title"] and i["link"].startswith("http")]


def _now():
    return datetime.now().isoformat(timespec="seconds")


def notify(text):
    """Posts to the configured Slack/Teams incoming webhook. Never raises."""
    if not config.WATCH_WEBHOOK_URL:
        return False
    try:
        requests.post(config.WATCH_WEBHOOK_URL, json={"text": text}, timeout=10).raise_for_status()
        return True
    except requests.RequestException as e:
        logger.warning("watch alert failed: %s", e)
        return False


def poll(feeds=None):
    """Reads the feeds once. Returns {"checked", "new": [items], "errors": [..]}."""
    new, errors = [], []
    for feed in feeds or config.WATCH_FEEDS:
        try:
            fetcher._check_allowed(feed)
            r = requests.get(feed, headers=fetcher.HEADERS, timeout=(10, 30))
            r.raise_for_status()
            entries = parse_feed(r.content)
        except Exception as e:
            errors.append(f"{feed}: {e}")
            continue
        for entry in entries:
            kind = classify(entry["title"], entry["link"])
            if not kind:
                continue
            with _lock:
                cur = _db.execute("insert or ignore into items (link, title, kind, published, feed, found_at) "
                                  "values (?,?,?,?,?,?)",
                                  (entry["link"], entry["title"], kind, entry["published"], feed, _now()))
                _db.commit()
                if cur.rowcount:
                    new.append(get(cur.lastrowid))
    with _lock:
        _db.execute("insert or replace into meta values ('last_poll', ?)", (_now(),))
        _db.commit()
    if new:
        notify(f"Affluense: {len(new)} new filing(s)\n"
               + "\n".join(f"- [{i['kind']}] {i['title']} {i['link']}" for i in new[:10]))
    return {"checked": len(feeds or config.WATCH_FEEDS), "new": new, "errors": errors}


def get(item_id):
    with _lock:
        row = _db.execute(f"select {', '.join(FIELDS)} from items where id=?", (item_id,)).fetchone()
    return dict(zip(FIELDS, row)) if row else None


def recent(limit=50):
    with _lock:
        rows = _db.execute(f"select {', '.join(FIELDS)} from items order by id desc limit ?", (limit,)).fetchall()
        last = _db.execute("select value from meta where key='last_poll'").fetchone()
    return [dict(zip(FIELDS, r)) for r in rows], (last[0] if last else None)


def _set(item_id, status, saved_id=None, note=None):
    with _lock:
        _db.execute("update items set status=?, saved_id=coalesce(?, saved_id), note=? where id=?",
                    (status, saved_id, note, item_id))
        _db.commit()


def analyze_item(item):
    """Runs the pipeline on one feed item, saves the report, alerts on a big lead. Returns the item."""
    _set(item["id"], "analyzing")
    try:
        result = pipeline.run_event({"name": item["title"][:160], "sources": [item["link"]]})
    except Exception as e:
        logger.exception("watch analysis failed for %s", item["link"])
        _set(item["id"], "failed", note=str(e)[:300])
        return get(item["id"])
    leads = result.get("people") or []
    if not (leads or result.get("institutions")):
        _set(item["id"], "no_leads", note=result.get("analysis_status"))
        return get(item["id"])
    saved_id = report.write(result).parent.name
    top = leads[0] if leads else None
    high = ((top or {}).get("amount") or {}).get("high") or 0
    note = f"top lead {top['name']}, up to ₹{high / 1e7:,.1f} cr" if top else "institutions only"
    _set(item["id"], "analyzed", saved_id, note)
    if top and high >= config.WATCH_ALERT_MIN_CRORE * 1e7 and (top.get("timing") or {}).get("status") == "now":
        notify(f"Affluense: {item['title']}\nTop lead {top['name']}: up to ₹{high / 1e7:,.1f} cr, cash likely "
               f"received now. Open analysis '{saved_id}'.")
    return get(item["id"])
