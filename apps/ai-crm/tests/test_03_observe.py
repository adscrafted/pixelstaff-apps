"""Acceptance tests 11-15: observe (no model)."""
from datetime import timedelta

from crm import db, observe
from crm.records import add_privacy_rule
from tests.conftest import NOW, OWNER, connect_mail, mail, setup_company


def ev(i, hours, attendees, status="confirmed", summary=None):
    s = NOW + timedelta(hours=hours)
    return {"id": f"e{i}", "summary": summary or f"Call {i}", "start": s.isoformat(),
            "end": (s + timedelta(minutes=30)).isoformat(), "status": status, "attendees": attendees}


def test_11_only_buyer_mail_kept(mcp):
    setup_company()
    connect_mail()
    add_privacy_rule("domain", "private.test", OWNER)
    mcp.messages = [
        mail(1, "Ana Buyer <ana@buyer.test>", "me@seller.test", "Pricing", "Can you send pricing?", thread="TB"),
        mail(2, "ana@buyer.test", "me@seller.test", "Re: Pricing", "Also, who else uses it?", thread="TB"),
        mail(3, "colleague@seller.test", "me@seller.test", "Lunch", "Lunch at 12?"),
        mail(4, "no-reply@tool.test", "me@seller.test", "Your invoice", "Invoice attached"),
        mail(5, "news@shop.test", "me@seller.test", "Sale!", "50% off", labels=["CATEGORY_PROMOTIONS"]),
        mail(6, "secret@private.test", "me@seller.test", "Private", "Personal matter"),
    ]
    observe.observe_all("test")
    items = db.q("SELECT external_id, direction FROM items ORDER BY id")
    assert [i["external_id"] for i in items] == ["m1", "m2"]
    assert [p["email"] for p in db.q("SELECT email FROM people")] == ["ana@buyer.test"]


def test_12_outbound_meeting_no_deal_idempotent(mcp):
    setup_company()
    connect_mail()
    db.q("INSERT INTO connections (kind, status, account, address) VALUES ('calendar', 'active', 'c1', "
         "'me@seller.test')")
    mcp.messages = [mail(1, "ana@buyer.test", "me@seller.test", "Pricing", "Send pricing?", thread="TB"),
                    mail(2, "me@seller.test", "ana@buyer.test", "Re: Pricing", "Here it is.", thread="TB")]
    mcp.events = [ev(1, 26, ["me@seller.test", "ana@buyer.test"]), ev(2, 30, ["colleague@seller.test"])]
    observe.observe_all("test")
    rows = {r["external_id"]: r for r in db.q("SELECT * FROM items")}
    assert rows["m1"]["direction"] == "in" and rows["m2"]["direction"] == "out"
    assert "e1" in rows and "e2" not in rows                   # internal-only meeting dropped
    assert db.val("SELECT count(*) FROM deals") == 0
    n = db.val("SELECT count(*) FROM items")
    observe.observe_all("test")
    assert db.val("SELECT count(*) FROM items") == n


def test_13_busy_mailbox_finishes_over_passes(mcp, monkeypatch):
    setup_company()
    cid = connect_mail()
    monkeypatch.setattr(observe, "MAX_PER_PASS", 3)
    mcp.page = 2
    mcp.messages = [mail(i, f"p{i}@buyer{i}.test", "me@seller.test", f"Hi {i}", f"Hello {i}") for i in range(7)]
    r = observe.observe_all("test")
    assert r["connections"][cid]["more"] is True and db.val("SELECT count(*) FROM items") == 4
    observe.observe_all("test")
    assert db.val("SELECT count(*) FROM items") == 7
    cur = db.val("SELECT cursor FROM connections WHERE id = %s", cid)
    assert "backlog" not in cur and cur.get("synced_to")


def test_14_personal_mailbox_not_whole_provider(mcp):
    connect_mail("me@gmail.com")
    db.q("UPDATE settings SET domain = 'gmail.com'")      # even if someone typed a free-mail domain
    mcp.messages = [mail(1, "friend.buyer@gmail.com", "me@gmail.com", "Quote", "Need a quote")]
    observe.observe_all("test")
    assert db.val("SELECT count(*) FROM items") == 1
    p = db.one("SELECT * FROM people")
    assert p["email"] == "friend.buyer@gmail.com"
    assert db.val("SELECT ext_id FROM companies WHERE id = %s", p["company_id"]) == "person:friend.buyer@gmail.com"


def test_15_cancelled_or_vanished_meeting_removed_with_prep(mcp):
    setup_company()
    db.q("INSERT INTO connections (kind, status, account, address) VALUES ('calendar', 'active', 'c1', "
         "'me@seller.test')")
    who = ["me@seller.test", "ana@buyer.test"]
    mcp.events = [ev(1, 20, who), ev(2, 22, who), ev(3, 24, who)]
    observe.observe_all("test")
    ids = {r["external_id"]: r["id"] for r in db.q("SELECT id, external_id FROM items WHERE kind = 'meeting'")}
    assert set(ids) == {"e1", "e2", "e3"}
    db.q("INSERT INTO plan_items (day, work_type, entity, entity_id, estimate) VALUES (%s, 'meeting_prep', 'item', "
         "%s, 8)", NOW.date(), ids["e2"])
    db.q("INSERT INTO items (kind, external_id, at, meta) VALUES ('prep', 'prep:x', now(), %s)",
         db.js({"meeting_item_id": ids["e2"]}))
    mcp.events = [ev(1, 20, who, status="cancelled"), ev(3, 24, who)]
    observe.observe_all("test")
    left = {r["external_id"] for r in db.q("SELECT external_id FROM items WHERE kind IN ('meeting', 'prep')")}
    assert left == {"e3"}
    assert db.val("SELECT count(*) FROM plan_items") == 0
