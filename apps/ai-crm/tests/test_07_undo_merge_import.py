"""Acceptance tests 30-32: undo, merge, import."""
import pytest

from crm import db, importer, observe, organize, plan, records
from crm.records import Actor, Refused
from tests.conftest import OWNER, connect_mail, mail, setup_company

CLERK = Actor("agent", "crm-clerk", "write")
DESK = Actor("agent", "deal-desk", "write")


def test_30_undo(mcp):
    setup_company()
    connect_mail()
    mcp.messages = [mail(1, "Ana <ana@buyer.test>", "me@seller.test", "Demo", "I'm the CFO. Budget is $9,000.")]
    obs = observe.observe_all("test")["run"]
    p = db.one("SELECT * FROM people")
    iid = db.val("SELECT id FROM items")
    r = organize.submit(p["company_id"], [
        {"kind": "person", "email": p["email"], "field": "title", "value": "CFO", "item": iid, "quote": "I'm the CFO"},
        {"kind": "deal", "deal": "new", "field": "amount", "value": 9000, "item": iid, "quote": "Budget is $9,000"},
        {"kind": "promise", "title": "Send pricing", "item": iid, "quote": "Budget is $9,000"}], CLERK)
    plan.set_cap(100, OWNER)
    item = [i for i in plan.plan()["items"] if i["work_type"] == "lead_reply"][0]
    plan.claim(item["id"], DESK)
    w = plan.submit_work(item["id"], {"draft": {"body": "Hi Ana"}}, DESK)
    assert db.val("SELECT count(*) FROM drafts") == 1
    u = records.undo_run(w["run"], OWNER)
    assert u["removed"] == {"drafts": 1} and "mailbox" in u["note"]
    u = records.undo_run(r["run"], OWNER)
    assert db.val("SELECT title FROM people") is None
    assert db.val("SELECT count(*) FROM deals") == 0 and db.val("SELECT count(*) FROM tasks") == 0
    assert db.val("SELECT count(*) FROM items") == 1                        # captured mail stays
    with pytest.raises(Refused, match="already undone"):
        records.undo_run(r["run"], OWNER)
    with pytest.raises(Refused, match="captured mail stays"):
        records.undo_run(obs, OWNER)


def test_31_merge_carries_proof_and_locks_and_undoes():
    keep = records.ensure_company("acme.test", "Acme")
    other = records.ensure_company("acme-inc.test", "Acme Inc")
    p = records.ensure_person("jo@acme-inc.test")
    iid = db.val("INSERT INTO items (kind, external_id, company_id, person_id, at, body) VALUES ('email', 'x', %s, %s, "
                 "now(), 'We sell outdoor gear in 40 stores') RETURNING id", other, p["id"])
    records.set_field("company", other, "summary", "Outdoor gear, 40 stores", CLERK, item_id=iid,
                      quote="outdoor gear in 40 stores")
    records.set_field("company", other, "industry", "Retail", OWNER)          # a person's value: locked
    m = records.merge("company", keep, other, OWNER)
    k = db.one("SELECT * FROM companies WHERE id = %s", keep)
    assert k["summary"] == "Outdoor gear, 40 stores" and k["industry"] == "Retail"
    proof = records.proof_of("company", keep)
    assert proof["summary"]["quote"] == "outdoor gear in 40 stores" and proof["summary"]["item_id"] == iid
    assert "industry" in records.locks_of("company", keep)
    assert db.val("SELECT company_id FROM people WHERE id = %s", p["id"]) == keep
    assert db.val("SELECT merged_into FROM companies WHERE id = %s", other) == keep
    records.undo_run(m["run"], OWNER)
    k = db.one("SELECT * FROM companies WHERE id = %s", keep)
    assert k["summary"] is None and k["industry"] is None and "industry" not in records.locks_of("company", keep)
    assert db.val("SELECT merged_into FROM companies WHERE id = %s", other) is None
    assert db.val("SELECT company_id FROM people WHERE id = %s", p["id"]) == other
    assert db.val("SELECT company_id FROM items WHERE id = %s", iid) == other


COMPANIES = "Record ID,Company name,Website,Industry,Create Date\n1,Acme,https://acme.test,Retail,2025-03-01\n" \
            "2,NoSite,,Retail,2025-03-02\n3,Acme Dup,acme.test,Retail,2025-03-03\n"
PEOPLE = "Record ID,Email,Full name,Job Title,Company ID\n10,jo@acme.test,Jo,CFO,1\n11,,Nobody,,1\n" \
         "12,pat@gmail.com,Pat,Owner,\n"
DEALS = "Deal ID,Deal Name,Company ID,Contact,Deal Stage,Amount,Close Date,Closed Date\n" \
        '100,Acme renewal,1,10,closedwon,"5,000",2026-01-31,\n101,Pat deal,,12,appointmentscheduled,1200,,\n' \
        "102,Weird,1,,weird stage,10,,\n"
MAP = {"columns": {
    "companies": {"Record ID": "ext_id", "Company name": "name", "Website": "domain", "Industry": "industry",
                  "Create Date": "created_at"},
    "people": {"Record ID": "ext_id", "Email": "email", "Full name": "name", "Job Title": "title",
               "Company ID": "company"},
    "deals": {"Deal ID": "ext_id", "Deal Name": "name", "Company ID": "company", "Contact": "person",
              "Deal Stage": "stage", "Amount": "amount", "Close Date": "expected_close", "Closed Date": "closed_at",
              "Bogus": "password"}},
    "stages": {"closedwon": "Won", "appointmentscheduled": "Meeting held", "weird stage": "Not a stage"}}
COUNTED = ("companies", "people", "deals")


def test_32_import(llm):
    files = {"companies": COMPANIES, "people": PEOPLE, "deals": DEALS}
    llm.replies = [MAP]
    r = importer.run_import(files, Actor("import", "import"))
    assert r["dry_run"] and r["model_call"] and all(db.val(f"SELECT count(*) FROM {t}") == 0 for t in COUNTED)
    assert r["would_import"] == {"companies": 1, "people": 2, "deals": 2}
    why = {(x["file"], x["row"]): x["why"] for x in r["left_out"]}
    assert why == {("companies", 2): "no website", ("companies", 3): "duplicate", ("people", 2): "no email",
                   ("deals", 3): "stage 'weird stage' has no match"}
    r2 = importer.run_import(files, Actor("import", "import"))
    assert r2["model_call"] is False and r2["reused"] and len(llm.requests) == 1
    done = importer.run_import(files, Actor("import", "import"), dry_run=False)
    assert len(llm.requests) == 1
    acme = db.one("SELECT * FROM companies WHERE domain = 'acme.test'")
    assert str(acme["created_at"].date()) == "2025-03-01" and acme["ext_id"] == "1"
    jo = db.one("SELECT * FROM people WHERE email = 'jo@acme.test'")
    assert jo["company_id"] == acme["id"] and jo["title"] == "CFO"
    renewal = db.one("SELECT * FROM deals WHERE name = 'Acme renewal'")
    assert (renewal["company_id"], renewal["person_id"]) == (acme["id"], jo["id"])
    assert renewal["status"] == "won" and renewal["closed_at"] is None          # no invented close time
    assert float(renewal["amount"]) == 5000 and str(renewal["expected_close"]) == "2026-01-31"
    pat = db.one("SELECT * FROM deals WHERE name = 'Pat deal'")
    assert db.val("SELECT ext_id FROM companies WHERE id = %s", pat["company_id"]) == "person:pat@gmail.com"
    assert pat["stage"] == "Meeting held"
    records.undo_run(done["run"], OWNER)
    assert all(db.val(f"SELECT count(*) FROM {t}") == 0 for t in COUNTED)
