"""Acceptance tests 33-37: privacy and the agent surface."""
import csv
import io

import pytest

from crm import actions, db, observe, query, records
from crm.records import Actor, Forbidden
from tests.conftest import NOW, connect_mail, mail, post, setup_company


def mcp_call(c, token, method, params=None, i=1):
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}},
                  headers={"authorization": f"Bearer {token}"})


def test_33_privacy(owner, mcp):
    setup_company()
    connect_mail()
    bo, ana = records.ensure_person("bo@buyer.test", "Bo"), records.ensure_person("ana@buyer.test", "Ana")
    cid = bo["company_id"]
    i_bo = db.val("INSERT INTO items (kind, external_id, company_id, person_id, at, body, participants) VALUES "
                  "('email', 'b1', %s, %s, %s, 'Bo private stuff', %s) RETURNING id", cid, bo["id"], NOW,
                  ["bo@buyer.test"])
    i_ana = db.val("INSERT INTO items (kind, external_id, company_id, person_id, at, body, participants) VALUES "
                   "('email', 'a1', %s, %s, %s, 'Ana here', %s) RETURNING id", cid, ana["id"], NOW,
                   ["ana@buyer.test", "bo@buyer.test"])
    db.q("INSERT INTO signals (type, text, person_id, company_id) VALUES ('need', 'Bo needs x', %s, %s)", bo["id"], cid)
    db.q("INSERT INTO tasks (kind, title, person_id, company_id) VALUES ('promise', 'Call Bo', %s, %s)", bo["id"], cid)
    db.q("INSERT INTO drafts (kind, person_id, company_id, body) VALUES ('follow_up', %s, %s, 'Hi Bo')", bo["id"], cid)
    records.set_field("person", bo["id"], "title", "VP", Actor("agent", "x"), item_id=i_bo, quote="Bo private")

    r = post(owner, "privacy_add", {"kind": "email", "value": "Bo@Buyer.test"})
    assert r.status_code == 200
    assert db.val("SELECT count(*) FROM items WHERE id = %s", i_bo) == 0
    assert db.val("SELECT participants FROM items WHERE id = %s", i_ana) == ["ana@buyer.test"]
    for t in ("signals", "tasks", "drafts"):
        assert db.val(f"SELECT count(*) FROM {t}") == 0, t
    assert db.val("SELECT count(*) FROM changes WHERE entity = 'person' AND quote IS NOT NULL") == 0
    # hidden everywhere, writes refused
    assert post(owner, "record", {"entity": "person", "id": bo["id"]}).status_code == 404
    assert post(owner, "search", {"text": "bo@"}).json()["people"] == []
    assert "bo@" not in post(owner, "context", {"ref": "buyer.test"}).json()["text"]
    assert query.run("SELECT email FROM people")["rows"] == [{"email": "ana@buyer.test"}]
    assert post(owner, "update_record", {"entity": "person", "id": bo["id"], "field": "title", "value": "x"}
                ).status_code == 403
    # new mail and the webhook store nothing
    mcp.messages = [mail(1, "bo@buyer.test", "me@seller.test", "Hi", "Bo again")]
    observe.observe_all("test")
    secret = post(owner, "webhook_rotate").json()["path"]
    assert owner.post(secret, json={"email": "bo@buyer.test", "message": "hello"}).json() == {"ok": True}
    assert db.val("SELECT count(*) FROM items WHERE person_id = %s", bo["id"]) == 0
    # agents cannot change the list
    with pytest.raises(Forbidden):
        actions.call("privacy_remove", {"id": 1}, Actor("agent", "x", "write"))
    rule = db.val("SELECT id FROM privacy_rules")
    assert post(owner, "privacy_remove", {"id": rule}).status_code == 200
    assert post(owner, "record", {"entity": "person", "id": bo["id"]}).status_code == 200


def test_34_mcp(owner):
    w = post(owner, "token_create", {"name": "crm-clerk", "scope": "write"}).json()["token"]
    rd = post(owner, "token_create", {"name": "reader", "scope": "read"}).json()["token"]
    assert w.startswith("crm_") and db.val("SELECT count(*) FROM agent_tokens WHERE hash = %s", w) == 0
    assert owner.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).status_code == 401
    assert mcp_call(owner, "crm_wrong", "initialize").status_code == 401
    init = mcp_call(owner, w, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert init["serverInfo"]["name"] == "ai-crm" and "tools" in init["capabilities"]
    names = {t["name"] for t in mcp_call(owner, w, "tools/list").json()["result"]["tools"]}
    assert {"submit_organize", "claim_item", "update_record", "pipeline"} <= names
    people_only = {a.name for a in actions.ACTIONS.values() if a.scope == "people"}
    assert people_only and not names & people_only
    rnames = {t["name"] for t in mcp_call(owner, rd, "tools/list").json()["result"]["tools"]}
    assert "pipeline" in rnames and not {a.name for a in actions.ACTIONS.values() if a.scope != "read"} & rnames
    c = records.ensure_company("acme.test", "Acme")
    args = {"entity": "company", "id": c, "field": "industry", "value": "Retail", "source": "their site says retail"}
    r = mcp_call(owner, rd, "tools/call", {"name": "update_record", "arguments": args}).json()["result"]
    assert r["isError"] and db.val("SELECT industry FROM companies") is None
    r = mcp_call(owner, w, "tools/call", {"name": "token_create", "arguments": {"name": "x", "scope": "write"}})
    assert r.json()["result"]["isError"] and db.val("SELECT count(*) FROM agent_tokens") == 2
    r = mcp_call(owner, w, "tools/call", {"name": "update_record", "arguments": args}).json()["result"]
    assert not r.get("isError") and r["structuredContent"]["changed"] == {"industry": "Retail"}
    assert db.val("SELECT industry FROM companies") == "Retail"
    assert db.val("SELECT count(*) FROM audit WHERE actor = 'agent:crm-clerk' AND action = 'update_record'") == 1
    assert db.val("SELECT actor FROM changes WHERE field = 'industry'") == "agent:crm-clerk"


def test_35_rest(owner):
    tok = post(owner, "token_create", {"name": "reader", "scope": "read"}).json()["token"]
    h = {"authorization": f"Bearer {tok}"}
    assert owner.get("/v1").status_code == 401
    listed = owner.get("/v1", headers=h).json()["actions"]
    assert "pipeline" in {a["name"] for a in listed}
    assert owner.post("/v1/pipeline", json={}).status_code == 401
    p = owner.post("/v1/pipeline", json={}, headers=h).json()
    assert [c["stage"] for c in p["columns"]][:2] == ["New", "Qualified"] and "weighted_total" in p
    assert owner.post("/v1/set_monthly_cap", json={"dollars": 100}, headers=h).status_code == 403


def test_36_webhook(owner):
    path = post(owner, "webhook_rotate").json()["path"]
    r = owner.post(path, json={"email": "New.Lead@prospect.test", "name": "Nia", "message": "Need a quote",
                               "company_size": "50"})
    assert r.status_code == 200
    item = db.one("SELECT * FROM items")
    p = db.one("SELECT * FROM people")
    assert item["kind"] == "form" and item["person_id"] == p["id"] and p["email"] == "new.lead@prospect.test"
    assert "Need a quote" in item["body"] and "company_size: 50" in item["body"]
    assert owner.post("/in/wrong-secret", json={"email": "x@y.test"}).status_code == 404
    assert owner.post(path, content=b"x" * 40000, headers={"content-type": "application/json"}).status_code == 413
    r = owner.post(path, content=b"email=form%40lead.test&message=hi",
                   headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and db.val("SELECT count(*) FROM items") == 2


def test_37_export_formula_safe(owner):
    c = records.ensure_company("evil.test", "x")
    db.q("UPDATE companies SET name = '=HYPERLINK(\"http://evil.test\")' WHERE id = %s", c)
    p = records.ensure_person("a@evil.test", "+cmd|' /C calc'!A0")
    text = owner.get("/export.csv").text
    rows = list(csv.reader(io.StringIO(text)))
    cells = [cell for r in rows for cell in r]
    assert "'=HYPERLINK(\"http://evil.test\")" in cells and "'+cmd|' /C calc'!A0" in cells
    assert not any(cell[:1] in ("=", "+", "-", "@") for cell in cells)
    assert p["id"]
