import json

import pytest

from engine import watcher
from engine.shared import config, library

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>SEBI RSS Feed</title>
<item><title>Letter of Offer - Acme Limited
 Buyback</title><link>https://www.sebi.gov.in/filings/buybacks/dec-2026/acme-limited_1.html</link>
<pubDate>02 Dec, 2026 +0530</pubDate></item>
<item><title>Adjudication Order in the matter of substantial acquisition of shares in Foo Ltd</title>
<link>https://www.sebi.gov.in/enforcement/orders/dec-2026/foo_2.html</link></item>
<item><title>Red Herring Prospectus of Bar Industries Limited</title>
<link>https://www.sebi.gov.in/filings/public-issues/dec-2026/bar_3.html</link></item>
<item><title>Technology Governance framework of MIIs</title>
<link>https://www.sebi.gov.in/legal/circulars/dec-2026/tech_4.html</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Open offer for shares of Baz Ltd</title><link href="https://example.com/baz"/>
<updated>2026-12-01</updated></entry></feed>"""


@pytest.fixture
def watch_db(monkeypatch):
    monkeypatch.setattr(watcher, "_db", watcher.connect(":memory:"))
    monkeypatch.setattr(watcher.fetcher, "_check_allowed", lambda url: None)


class _Resp:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass


def test_feed_items_are_classified_and_enforcement_is_ignored():
    items = watcher.parse_feed(RSS) + watcher.parse_feed(ATOM)
    kinds = {i["title"]: watcher.classify(i["title"], i["link"]) for i in items}

    assert kinds == {"Letter of Offer - Acme Limited Buyback": "buyback",
                     "Adjudication Order in the matter of substantial acquisition of shares in Foo Ltd": None,
                     "Red Herring Prospectus of Bar Industries Limited": "ipo",
                     "Technology Governance framework of MIIs": None,
                     "Open offer for shares of Baz Ltd": "acquisition"}


def test_poll_stores_new_items_once_and_alerts(monkeypatch, watch_db):
    alerts = []
    monkeypatch.setattr(watcher.requests, "get", lambda *a, **k: _Resp(RSS))
    monkeypatch.setattr(watcher, "notify", alerts.append)

    first = watcher.poll(["https://www.sebi.gov.in/sebirss.xml"])
    second = watcher.poll(["https://www.sebi.gov.in/sebirss.xml"])

    assert [i["kind"] for i in first["new"]] == ["buyback", "ipo"] and second["new"] == []
    assert len(alerts) == 1 and "2 new filing(s)" in alerts[0]
    items, last_poll = watcher.recent()
    assert len(items) == 2 and items[0]["status"] == "new" and last_poll


def test_analyze_item_saves_report_and_alerts_on_big_now_lead(monkeypatch, watch_db):
    monkeypatch.setattr(watcher.requests, "get", lambda *a, **k: _Resp(RSS))
    monkeypatch.setattr(watcher, "notify", lambda text: None)
    item = watcher.poll(["https://feed"])["new"][0]
    lead = {"name": "Asha Verma", "amount": {"high": 50e7}, "timing": {"status": "now"}}
    result = {"event": item["title"], "people": [lead], "institutions": [], "analysis_status": "complete"}
    monkeypatch.setattr(watcher.pipeline, "run_event", lambda spec: result)
    monkeypatch.setattr(watcher.report, "write", lambda res: config.OUT_DIR / "acme-buyback" / "report.md")
    alerts = []
    monkeypatch.setattr(watcher, "notify", alerts.append)

    done = watcher.analyze_item(item)

    assert done["status"] == "analyzed" and done["saved_id"] == "acme-buyback"
    assert "Asha Verma" in done["note"] and len(alerts) == 1 and "₹50.0 cr" in alerts[0]


def _save(folder, report):
    (config.OUT_DIR / folder).mkdir()
    (config.OUT_DIR / folder / "report.json").write_text(json.dumps(report), encoding="utf-8")


def test_library_flattens_leads_and_finds_people_across_events():
    lead = {"name": "Rajesh Sharma", "link": "sold_in_offer", "amount": {"low": 1e7, "high": 2e7},
            "timing": {"status": "now"}, "confidence": 0.8, "evidence": [{"url": "u1"}, {"url": "u1"}]}
    _save("a-ipo", {"event": "A IPO", "event_info": {"kind": "ipo"}, "people": [lead], "institutions": []})
    _save("b-buyback", {"event": "B Buyback", "people": [dict(lead, name="Mr. Rajesh Sharma", amount={"high": 9e7}),
                                                         dict(lead, name="R Sharma")],
                        "institutions": [{"name": "Tiger Holdings Limited"}]})

    reports = library.load_reports()
    rows = library.leads(reports)
    profile = library.person("Rajesh Sharma", reports)

    assert {r["saved_id"] for r in reports} == {"a-ipo", "b-buyback"}
    assert len(rows) == 4 and next(r for r in rows if r["event"] == "A IPO")["sources"] == 1
    assert [a["event"] for a in profile["appearances"]] == ["B Buyback", "A IPO"]      # biggest first
    assert profile["possible_matches"] == ["R Sharma"]


def test_leads_person_and_watch_endpoints(monkeypatch, watch_db):
    from backend import app as api
    from fastapi.testclient import TestClient

    _save("a-ipo", {"event": "A IPO", "people": [{"name": "Rajesh Sharma"}], "institutions": []})
    client = TestClient(api.app)

    assert client.get("/api/leads").json()["rows"][0]["name"] == "Rajesh Sharma"
    assert client.get("/api/person", params={"name": "Rajesh Sharma"}).json()["appearances"][0]["saved_id"] == "a-ipo"
    assert client.get("/api/person", params={"name": "Nobody Here"}).status_code == 404
    assert client.get("/api/watch").json()["items"] == []
    assert client.post("/api/watch/poll").status_code in (401, 503)        # polling needs the log sign-in
