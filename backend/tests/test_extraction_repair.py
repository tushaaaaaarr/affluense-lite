"""Extraction hardening: schema validation, JSON retry, and the one-pass self-correction."""
import json

from engine.steps import extractor

SOURCE = ("Price band Rs 100 to Rs 120 per equity share. Asha Verma, Promoter Selling Shareholder, "
          "is offering up to 2,00,000 equity shares in the offer for sale.")
GOOD_QUOTE = ("Asha Verma, Promoter Selling Shareholder, is offering up to 2,00,000 equity shares "
              "in the offer for sale.")


def _fake(replies, calls):
    def ask(system, prompt, stage, event, person="", max_tokens=0, model=None, json_mode=False):
        calls.append((stage, prompt))
        assert json_mode
        return replies.get(stage, "")
    return ask


def _person(name, quote, **extra):
    return {"name": name, "link": "sold_in_offer", "shares_text": "up to 2,00,000 equity shares",
            "quote": quote, **extra}


def test_miscopied_quote_is_repaired_once(monkeypatch):
    calls = []
    monkeypatch.setattr(extractor.llm, "ask", _fake({
        # the model skipped words, so the quote is not in the source
        "extract": json.dumps({"event": {}, "people": [
            _person("Asha Verma", "Asha Verma, Promoter, is offering up to 2,00,000 equity shares")]}),
        "extract_repair": json.dumps({"people": [_person("Asha Verma", GOOD_QUOTE)]}),
    }, calls))

    res = extractor.extract("https://example.com/rhp", SOURCE, "Test IPO")

    assert [stage for stage, _ in calls] == ["extract", "extract_repair"]
    assert "quote not found in source" in calls[1][1]
    assert res["repaired"] == 1 and res["dropped"] == []
    person = res["people"][0]
    assert person["name"] == "Asha Verma" and person["shares"] == 200000 and person["repaired"]


def test_repair_cannot_add_new_people(monkeypatch):
    monkeypatch.setattr(extractor.llm, "ask", _fake({
        "extract": json.dumps({"people": [_person("Ghost Person", "Ghost Person sold everything yesterday")]}),
        "extract_repair": json.dumps({"people": [_person("Asha Verma", GOOD_QUOTE)]}),
    }, []))

    res = extractor.extract("https://example.com/rhp", SOURCE, "Test IPO")

    assert res["repaired"] == 0 and res["people"] == []
    assert res["dropped"][0]["name"] == "Ghost Person"


def test_malformed_entry_is_dropped_without_losing_the_rest(monkeypatch):
    calls = []
    monkeypatch.setattr(extractor.llm, "ask", _fake({
        "extract": json.dumps({"people": [{"name": "No Quote Person", "link": "other"},
                                          _person("Asha Verma", GOOD_QUOTE, shares_text=None, shares=200000)]}),
    }, calls))

    res = extractor.extract("https://example.com/rhp", SOURCE, "Test IPO")

    assert [p["name"] for p in res["people"]] == ["Asha Verma"]
    assert res["people"][0]["shares"] == 200000          # bare number still has to appear in the quote
    assert res["dropped"] == [{"name": "No Quote Person", "why": ["malformed model output (quote)"]}]
    assert [stage for stage, _ in calls] == ["extract"]   # nothing repairable, so no extra call


def test_invalid_json_gets_one_retry(monkeypatch):
    calls = []
    monkeypatch.setattr(extractor.llm, "ask", _fake({
        "extract": "Sure! Here are the sellers I found.",
        "extract_retry": json.dumps({"people": [_person("Asha Verma", GOOD_QUOTE)]}),
    }, calls))

    res = extractor.extract("https://example.com/rhp", SOURCE, "Test IPO")

    assert [stage for stage, _ in calls] == ["extract", "extract_retry"]
    assert [p["name"] for p in res["people"]] == ["Asha Verma"]


def test_cut_off_reply_is_not_retried(monkeypatch):
    calls = []
    monkeypatch.setattr(extractor.llm, "ask", _fake({"extract": ""}, calls))

    res = extractor.extract("https://example.com/rhp", SOURCE, "Test IPO")

    assert len(calls) == 1
    assert res["dropped"] == [{"why": ["model gave bad JSON"]}]
