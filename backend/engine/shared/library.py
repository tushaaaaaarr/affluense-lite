"""Read-only view over saved reports in outputs/: load them, flatten their leads into one table,
and find every appearance of a person across events."""
import json

from engine.shared import config
from engine.steps import resolver

GROUPS = (("people", "person"), ("institutions", "institution"))


def load_reports(limit=200):
    """Newest first. Each report gets its folder name as saved_id."""
    paths = sorted(config.OUT_DIR.glob("*/report.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    reports = []
    for path in paths[:limit]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        data["saved_id"] = path.parent.name
        reports.append(data)
    return reports


def iter_leads(reports):
    for report in reports:
        for group, category in GROUPS:
            for rank, lead in enumerate(report.get(group) or [], 1):
                yield report, category, rank, lead


def lead_row(report, category, rank, lead):
    ev = report.get("event_info") or {}
    amount = lead.get("amount") or {}
    return {
        "name": lead.get("name"),
        "category": category,
        "rank": rank,
        "event": report.get("event"),
        "saved_id": report.get("saved_id"),
        "kind": ev.get("kind"),
        "event_date": ev.get("date"),
        "role": lead.get("role"),
        "link": lead.get("link"),
        "amount_low": amount.get("low"),
        "amount_high": amount.get("high"),
        "amount_kind": amount.get("kind"),
        "timing": (lead.get("timing") or {}).get("status") or "unknown",
        "confidence": lead.get("confidence"),
        "score": lead.get("score"),
        "sources": len({e.get("url") for e in lead.get("evidence") or []}),
    }


def leads(reports):
    return [lead_row(*item) for item in iter_leads(reports)]


def person(name, reports):
    """Every appearance of this name (resolver says 'same'); look-alikes are listed, not merged."""
    appearances, similar = [], set()
    for report, category, rank, lead in iter_leads(reports):
        match = resolver.compare(name, lead.get("name") or "")
        if match == "same":
            appearances.append({**lead_row(report, category, rank, lead),
                                "brief": lead.get("brief"),
                                "working": (lead.get("amount") or {}).get("working"),
                                "timing_text": (lead.get("timing") or {}).get("text"),
                                "confidence_why": lead.get("confidence_why") or [],
                                "evidence": lead.get("evidence") or []})
        elif match == "maybe":
            similar.add(lead.get("name"))
    appearances.sort(key=lambda a: a["amount_high"] or 0, reverse=True)
    return {"name": appearances[0]["name"] if appearances else name,
            "appearances": appearances,
            "possible_matches": sorted(similar - {a["name"] for a in appearances})}
