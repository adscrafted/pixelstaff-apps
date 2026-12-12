"""Acceptance tests 16-20: organize."""
import pytest

from crm import actions, db, organize, records
from crm.records import Actor, Forbidden, Refused
from tests.conftest import NOW, OWNER, post

CLERK = Actor("agent", "crm-clerk", "write")
IN = ("Thanks for the demo. I'm the Head of Supply Chain and I make the call here. Our budget is $24,000 per year. "
      "Let's move to a proposal for the Pro plan.")
OUT = "Great talking. I'll send the proposal by Friday."


def seed():
    p = records.ensure_person("ana@buyer.test", "Ana")
    i1 = db.val("INSERT INTO items (kind, external_id, company_id, person_id, at, direction, subject, body) VALUES "
                "('email', 'm1', %s, %s, %s, 'in', 'Demo', %s) RETURNING id", p["company_id"], p["id"], NOW, IN)
    i2 = db.val("INSERT INTO items (kind, external_id, company_id, person_id, at, direction, subject, body) VALUES "
                "('email', 'm2', %s, %s, %s, 'out', 'Re: Demo', %s) RETURNING id", p["company_id"], p["id"], NOW, OUT)
    return p, i1, i2


def good_facts(i1, i2):
    return [{"kind": "deal", "deal": "new", "field": "stage", "value": "Proposal", "item": i1,
             "quote": "Let's move to a proposal"},
            {"kind": "deal", "deal": "new", "field": "amount", "value": 24000, "item": i1,
             "quote": "Our budget is $24,000 per year"},
            {"kind": "promise", "title": "Send the proposal", "due": "2026-12-11", "item": i2,
             "quote": "I'll send the proposal by Friday"},
            {"kind": "signal", "type": "budget", "text": "Budget $24k/yr", "item": i1, "quote": "budget is $24,000"},
            {"kind": "person", "email": "ana@buyer.test", "field": "title", "value": "Head of Supply Chain",
             "item": i1, "quote": "I'm the Head of Supply Chain"},
            {"kind": "person", "email": "ana@buyer.test", "field": "role", "value": "decision maker", "item": i1,
             "quote": "I make the call"}]


def test_16_organize_result(llm):
    p, i1, i2 = seed()
    r = organize.submit(p["company_id"], good_facts(i1, i2), CLERK)
    assert r["refused"] == [] and len(r["applied"]) == 6
    d = db.one("SELECT * FROM deals")
    assert db.val("SELECT count(*) FROM deals") == 1
    assert (d["stage"], d["status"], float(d["amount"]), d["source"]) == ("Proposal", "open", 24000.0, "inbound")
    proof = records.proof_of("deal", d["id"])["stage"]
    assert proof["item_id"] == i1 and proof["quote"] == "Let's move to a proposal"
    t = db.one("SELECT * FROM tasks")
    assert t["kind"] == "promise" and str(t["due"]) == "2026-12-11" and t["item_id"] == i2
    s = db.one("SELECT * FROM signals")
    assert s["type"] == "budget" and s["item_id"] == i1 and s["quote"]
    person = db.one("SELECT * FROM people WHERE id = %s", p["id"])
    assert person["title"] == "Head of Supply Chain" and person["role"] == "decision maker"
    assert db.val("SELECT count(*) FROM items WHERE read_at IS NULL") == 0


def test_17_quote_not_in_text_dropped():
    p, i1, _ = seed()
    r = organize.submit(p["company_id"], [{"kind": "deal", "deal": "new", "field": "amount", "value": 99000,
                                           "item": i1, "quote": "our budget is $99,000"}], CLERK)
    assert r["applied"] == [] and "quote not found" in r["refused"][0]["reason"]
    assert db.val("SELECT count(*) FROM deals") == 0
    assert "quote not found" in db.val("SELECT text FROM run_steps WHERE run_id = %s", r["run"])


def test_18_no_new_items_no_model_call(llm):
    assert organize.run_in_app() == {"companies": 0, "model_calls": 0}
    assert llm.requests == []
    p, i1, i2 = seed()
    llm.replies = [{"facts": good_facts(i1, i2)[:1]}]
    r = organize.run_in_app()
    assert r["model_calls"] == 1 and len(llm.requests) == 1
    assert llm.requests[0]["body"]["model"] == "claude-haiku-5-5"          # short items: the cheap model
    assert organize.run_in_app()["model_calls"] == 0 and len(llm.requests) == 1


def test_19_person_edit_locks(owner):
    p, i1, i2 = seed()
    organize.submit(p["company_id"], good_facts(i1, i2)[:2], CLERK)
    did = db.val("SELECT id FROM deals")
    assert post(owner, "update_record", {"entity": "deal", "id": did, "field": "amount", "value": 30000}
                ).status_code == 200
    assert "amount" in records.locks_of("deal", did)
    r = organize.submit(p["company_id"], [{"kind": "deal", "deal": did, "field": "amount", "value": 24000,
                                           "item": i1, "quote": "Our budget is $24,000"}], CLERK)
    assert "locked" in r["refused"][0]["reason"]
    assert float(db.val("SELECT amount FROM deals")) == 30000
    with pytest.raises(Forbidden):
        actions.call("unlock_field", {"entity": "deal", "id": did, "field": "amount"}, CLERK)
    assert post(owner, "unlock_field", {"entity": "deal", "id": did, "field": "amount"}).status_code == 200
    r = organize.submit(p["company_id"], [{"kind": "deal", "deal": did, "field": "amount", "value": 24000,
                                           "item": i1, "quote": "Our budget is $24,000"}], CLERK)
    assert r["refused"] == [] and float(db.val("SELECT amount FROM deals")) == 24000


def test_20_stage_rules():
    p, i1, i2 = seed()
    organize.submit(p["company_id"], good_facts(i1, i2)[:1], CLERK)
    did = db.val("SELECT id FROM deals")
    with pytest.raises(Refused, match="Unknown stage 'Contract sent'. Stages: New"):
        records.set_field("deal", did, "stage", "Contract sent", OWNER)
    records.set_field("deal", did, "status", "won", OWNER)
    d = db.one("SELECT * FROM deals")
    assert d["stage"] == "Won" and d["status"] == "won" and d["closed_at"] == NOW
    records.set_field("deal", did, "status", "open", OWNER)        # reopen clears the close time
    d = db.one("SELECT * FROM deals")
    assert d["status"] == "open" and d["closed_at"] is None and d["stage"] == "New"
    r = organize.submit(p["company_id"], [{"kind": "deal", "deal": did, "field": "status", "value": "lost",
                                           "item": i1, "quote": "Thanks for the demo"}], CLERK)
    assert "locked" in r["refused"][0]["reason"]                   # the person's status change locked the stage
    assert db.val("SELECT stage FROM deals") == "New"
