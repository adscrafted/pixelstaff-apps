"""Acceptance tests 21-26: act and budget."""
from datetime import timedelta

import pytest

from crm import db, observe, organize, plan, records
from crm.records import Actor, Refused
from tests.conftest import NOW, OWNER, connect_mail, mail, setup_company

DESK = Actor("agent", "deal-desk", "write")
USAGE = {"model": "claude-sonnet-5-5", "input_tokens": 20000, "output_tokens": 1500}


def lead(n, at=None):
    p = records.ensure_person(f"lead{n}@co{n}.test", f"Lead {n}")
    db.q("INSERT INTO items (kind, external_id, company_id, person_id, at, direction, subject, body) VALUES "
         "('email', %s, %s, %s, %s, 'in', 'Hello', 'Interested in a demo') ", f"l{n}", p["company_id"], p["id"],
         at or NOW - timedelta(hours=n + 1))
    return p


def test_21_outcomes_sentence():
    r = plan.set_outcomes("10 qualified meetings a month, no deal sits idle more than a week. "
                          "Never email anyone at rival.test.", OWNER)
    got = {o["key"]: o["target"] for o in r["outcomes"]}
    assert got == {"qualified_meetings": 10, "max_idle_days": 7}
    assert db.val("SELECT idle_days FROM settings") == 7
    assert [i["text"] for i in db.q("SELECT text FROM instructions")] == ["Never email anyone at rival.test"]
    r = plan.set_outcomes("whatever", OWNER, parsed=[{"key": "bogus", "target": 3}, {"key": "won_deals", "target": 2}])
    assert r["dropped"] == ["bogus"] and [o["key"] for o in r["outcomes"]] == ["won_deals"]
    assert [x["key"] for x in db.q("SELECT key FROM outcomes")] == ["won_deals"]


def test_22_cap_rules():
    b = plan.budget()
    assert b["base_month"] == 20 * 31                       # estimate 20 cents/day x 31 days, no mailbox yet
    with pytest.raises(Refused, match=r"\$6\.20 a month"):
        plan.set_cap(5, OWNER)
    plan.set_cap(0, OWNER)
    lead(1)
    p = plan.plan()
    assert p["budget"]["ranked_on"] is False and p["cut_after"] == 0 and p["items"][0]["line"] == "below"
    plan.set_cap(50, OWNER)
    assert plan.plan()["items"][0]["line"] == "above"


def test_23_plan_sorted_with_cut():
    for n in range(3):
        lead(n)
    p = records.ensure_person("buyer@deal.test")
    db.q("INSERT INTO deals (company_id, person_id, name, stage, amount, waiting_on_us) VALUES (%s, %s, 'Big', "
         "'Proposal', 40000, true)", p["company_id"], p["id"])
    plan.set_cap(7, OWNER)                                     # share = (700 - 20*23) / 23 = about 10 cents today
    r = plan.plan()
    above = [i for i in r["items"] if i["line"] == "above"]
    below = [i for i in r["items"] if i["line"] == "below"]
    assert above and below and r["cut_after"] == len(above)
    scores = [float(i["score"]) for i in db.q("SELECT score FROM plan_items ORDER BY score DESC")]
    assert scores == sorted(scores, reverse=True)
    assert [float(i["score"]) for i in above] == sorted([float(i["score"]) for i in above], reverse=True)
    assert above[0]["work_type"] == "follow_up"                 # a $40k deal waiting on us beats a cold lead
    more = r["more_budget_would_buy"]
    assert more["items"] == len(below) and more["cost_cents"] > 0 and more["value_cents"] > 0


def test_24_meeting_prep():
    p = records.ensure_person("ana@buyer.test", "Ana")
    mid = db.val("INSERT INTO items (kind, external_id, company_id, person_id, at, subject, participants, meta) VALUES "
                 "('meeting', 'e1', %s, %s, %s, 'Pricing call', %s, %s) RETURNING id", p["company_id"], p["id"],
                 NOW + timedelta(hours=20), ["ana@buyer.test"], db.js({"moves": 0}))
    plan.set_cap(100, OWNER)
    item = [i for i in plan.plan()["items"] if i["work_type"] == "meeting_prep"][0]
    c = plan.claim(item["id"], DESK)
    assert c["meeting"]["id"] == mid
    r = plan.submit_work(item["id"], {"prep": {"Goal": "Agree pilot scope", "Risks": "Budget"}, "usage": USAGE}, DESK)
    assert r["cost_cents"] > 0
    assert float(db.val("SELECT actual_cost FROM plan_items WHERE id = %s", item["id"])) == r["cost_cents"]
    prep = db.one("SELECT * FROM items WHERE kind = 'prep'")
    assert prep["company_id"] == p["company_id"] and "Agree pilot scope" in prep["body"]
    assert not [i for i in plan.plan()["items"] if i["work_type"] == "meeting_prep" and i["status"] == "planned"]


def test_25_drafts_not_sent_and_reused(mcp):
    setup_company()
    connect_mail()
    p = lead(1)
    plan.set_cap(100, OWNER)
    item = plan.plan()["items"][0]
    plan.claim(item["id"], DESK)
    plan.submit_work(item["id"], {"draft": {"subject": "Re: Hello", "body": "Happy to show you."}, "usage": USAGE},
                     DESK)
    d = db.one("SELECT * FROM drafts")
    assert d["status"] == "mailbox" and d["to_addr"] == p["email"] and d["mailbox_draft_id"] == "draft-1"
    assert set(mcp.tools()) == {"create_draft"} and not any("send" in t for t in mcp.tools())
    # interrupted work: the item is picked up again; the same draft comes back, no second one is made
    db.q("UPDATE plan_items SET status = 'claimed' WHERE id = %s", item["id"])
    c = plan.claim(item["id"], DESK)
    assert c["existing_draft"]["body"] == "Happy to show you."
    plan.submit_work(item["id"], {"draft": {"subject": "Re: Hello", "body": "A different text"}}, DESK)
    assert db.val("SELECT count(*) FROM drafts") == 1
    assert db.val("SELECT body FROM drafts") == "Happy to show you."
    assert len(mcp.drafts) == 1


def test_26_ledger_splits_base_and_ranked(mcp):
    setup_company()
    connect_mail()
    mcp.messages = [mail(1, "ana@buyer.test", "me@seller.test", "Hi", "Interested")]
    observe.observe_all("test")
    cid = db.val("SELECT company_id FROM people")
    organize.submit(cid, [], Actor("agent", "crm-clerk"), usage={"model": "claude-haiku-5-5", "input_tokens": 3000,
                                                                 "output_tokens": 300})
    plan.set_cap(100, OWNER)
    item = plan.plan()["items"][0]
    plan.claim(item["id"], DESK)
    plan.submit_work(item["id"], {"not_lead": "vendor pitch", "usage": USAGE}, DESK)
    rows = db.q("SELECT what, base FROM ledger ORDER BY id")
    assert [(r["what"].split(" ")[0], r["base"]) for r in rows] == [("connector", True), ("organize", True),
                                                                    ("lead_reply", False)]
    b = plan.budget()
    assert b["base_today"] > 0 and b["ranked_today"] > 0
