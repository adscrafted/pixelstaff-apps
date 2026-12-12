"""Acceptance tests 38-45: jobs, sample data, the agent team pack, deploy."""
import json
import os
import re
import subprocess
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest

from crm import actions, config, db, jobs, mailcal, plan, records, sample
from tests.conftest import NOW, OWNER, post

APP = Path(__file__).resolve().parents[1]
PACK = APP.parents[1] / "teams" / "ai-crm" / "pack"


# ---- 38 jobs -----------------------------------------------------------------------------------------------------
def test_38_one_running_job(monkeypatch):
    ran = []
    monkeypatch.setitem(jobs.HANDLERS, "t", lambda p: ran.append(p["n"]) or {"n": p["n"]})
    a, b = jobs.enqueue("t", {"n": 1}), jobs.enqueue("t", {"n": 2})
    assert jobs.enqueue("t", {"n": 3}, dedupe="hour-1") and jobs.enqueue("t", {"n": 3}, dedupe="hour-1") is None
    first = jobs.claim()
    assert first["id"] == a
    with pytest.raises(psycopg.errors.UniqueViolation):        # the database itself refuses a second running job
        db.q("UPDATE jobs SET status = 'running' WHERE id = %s", b)
    assert jobs.claim() is None
    jobs.finish(a)
    assert jobs.run_one()["job"] == b and ran == [2]
    # a job whose worker died (no heartbeat for 5 minutes) is requeued and picked up again
    c = jobs.claim()
    config.set_now(NOW + timedelta(minutes=4))
    assert jobs.requeue_dead() == 0
    config.set_now(NOW + timedelta(minutes=6))
    assert jobs.run_one()["job"] == c["id"] and ran == [2, 3]
    assert db.val("SELECT note FROM jobs WHERE id = %s", c["id"]) is not None


def test_38_scheduler_enqueues_once_per_hour():
    assert jobs.schedule_tick() == []                       # schedule off
    db.q("UPDATE settings SET schedule_on = true")
    assert len(jobs.schedule_tick()) == 1 and jobs.schedule_tick() == []
    config.set_now(NOW + timedelta(hours=1))
    assert len(jobs.schedule_tick()) == 1


# ---- 39 sample data ----------------------------------------------------------------------------------------------
def test_39_sample_data(owner):
    r = post(owner, "sample", {"do": "load"}).json()
    assert r["loaded"] == 6 and r["outcomes"] and r["monthly_cap_cents"] == 3000
    assert db.val("SELECT count(*) FROM outcomes") > 0 and db.val("SELECT monthly_cap FROM settings") == 3000
    for page in ("pipeline", "plan", "brief_facts", "spend"):
        assert post(owner, page).status_code == 200
    mine = post(owner, "create_record", {"entity": "company", "fields": {"domain": "mine.test"}}).json()["id"]
    sid = db.val("SELECT id FROM companies WHERE sample LIMIT 1")
    post(owner, "add_note", {"ref": str(sid), "text": "a note I wrote"})
    post(owner, "sample", {"do": "clear"})
    assert db.val("SELECT count(*) FROM companies WHERE sample") == 0
    assert db.val("SELECT count(*) FROM companies WHERE id = %s", mine) == 1
    assert db.val("SELECT count(*) FROM outcomes") == 0
    # a user's own outcomes and cap are not overwritten by loading samples later
    plan.set_outcomes("5 deals won a month", OWNER)
    plan.set_cap(80, OWNER)
    r = sample.load()
    assert "outcomes" not in r and float(db.val("SELECT monthly_cap FROM settings")) == 8000
    assert [o["key"] for o in db.q("SELECT key FROM outcomes")] == ["won_deals"]


# ---- 40-44 agent team --------------------------------------------------------------------------------------------
def pack_text() -> str:
    return "\n".join(p.read_text() for p in sorted(PACK.rglob("*")) if p.is_file())


def test_40_pack_loads_with_routines_inactive():
    m = json.loads((PACK / "openbot-import.json").read_text())
    assert m["format"] == "openbot-agent-import" and m["version"] == 1 and m["source"]["app"] == "pixelstaff"
    assert sorted(p.name for p in PACK.iterdir()) == ["agents", "openbot-import.json"]      # nothing loose at root
    keys = [a["key"] for a in m["agents"]]
    assert keys == ["crm-clerk", "deal-desk", "brief-writer", "coach"]
    skills_seen = {}
    for a in m["agents"]:
        assert re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", a["key"]) and len(a["key"]) <= 64
        assert 0 < len(a["name"]) <= 80 and len(a["title"]) <= 120 and 0 < len(a["description"]) <= 2000
        assert "model" not in a and a["avatar"] is None and a["files"] is None
        assert len(a["memories"]) <= 64 and all(0 < len(x) <= 500 for x in a["memories"])
        assert a["routines"] and all(r["active"] is False for r in a["routines"])
        for r in a["routines"]:
            s = r["schedule"]
            assert 0 < len(r["name"]) <= 80 and r["instruction"].strip()
            assert (s["kind"] == "hourly" and 0 <= s["minute"] <= 59) or \
                   (s["kind"] in ("daily", "weekdays") and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", s["time"])) or \
                   (s["kind"] == "weekly" and 0 <= s["weekday"] <= 6 and re.fullmatch(r"\d\d:\d\d", s["time"]))
        for path in a["skills"]:
            assert path.startswith(f"agents/{a['key']}/skills/")
            md = (PACK / path / "SKILL.md").read_text()
            fm = md.split("---")[1]
            name = re.search(r"^name: (.+)$", fm, re.M).group(1).strip()
            desc = re.search(r'^description: "(.+)"$', fm, re.M).group(1)
            assert name == path.rsplit("/", 1)[1] and len(desc) <= 1024
            assert skills_seen.setdefault(name, md) == md                 # a shared skill is identical everywhere
        assert "crm-team-rules" in [p.rsplit("/", 1)[1] for p in a["skills"]]
    listing = json.loads((PACK.parent / "listing.json").read_text())
    assert set(listing["skills"]) == set(skills_seen) and len(listing["summary"]) <= 160
    # private names to keep out of catalog text come from the environment, so this public repo never lists them
    forbidden = [w.strip().lower() for w in os.environ.get("CATALOG_FORBIDDEN_WORDS", "").split(",") if w.strip()]
    text = (pack_text() + json.dumps(listing)).lower()
    assert not [w for w in forbidden if w in text]
    assert not re.search(r"[\w.+-]+@[\w-]+\.(com|net|org|io)\b", text)


def _mcp(client, tok, name, args):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": name, "arguments": args}},
                    headers={"authorization": f"Bearer {tok}"}).json()["result"]
    return r


@pytest.fixture
def agent_token(owner):
    return post(owner, "token_create", {"name": "ai-crm-team", "scope": "write"}).json()["token"]


def test_41_fake_agent_organize_one_good_one_bad(owner, agent_token):
    p = records.ensure_person("ana@buyer.test", "Ana")
    db.q("INSERT INTO items (kind, external_id, company_id, person_id, at, direction, body) VALUES ('email', 'm1', "
         "%s, %s, %s, 'in', 'We want 40 seats by March. I lead purchasing.')", p["company_id"], p["id"], NOW)
    pk = _mcp(owner, agent_token, "next_company", {})["structuredContent"]["packet"]
    n = pk["items"][0]["n"]
    facts = [{"kind": "person", "email": "ana@buyer.test", "field": "title", "value": "Head of Purchasing",
              "item": n, "quote": "I lead purchasing"},
             {"kind": "deal", "deal": "new", "field": "amount", "value": 50000, "item": n,
              "quote": "budget is $50,000"}]
    r = _mcp(owner, agent_token, "submit_organize", {"company_id": pk["company"]["id"], "facts": facts,
                                                    "upto": pk["upto"]})["structuredContent"]
    assert [a["fact"] for a in r["applied"]] == [0]
    assert r["refused"][0]["fact"] == 1 and "quote not found" in r["refused"][0]["reason"]
    assert db.val("SELECT title FROM people") == "Head of Purchasing" and db.val("SELECT count(*) FROM deals") == 0
    assert _mcp(owner, agent_token, "next_company", {})["structuredContent"]["packet"] is None


def _leads(n):
    for i in range(n):
        p = records.ensure_person(f"lead{i}@co{i}.test")
        db.q("INSERT INTO items (kind, external_id, company_id, person_id, at, direction, body) VALUES ('email', %s, "
             "%s, %s, %s, 'in', 'hi')", f"l{i}", p["company_id"], p["id"], NOW - timedelta(hours=1))


USAGE = {"model": "claude-sonnet-5-5", "input_tokens": 1500, "output_tokens": 400}


def test_42_claim_after_budget_used_says_stop(owner, agent_token):
    _leads(2)
    plan.set_cap(7, OWNER)
    items = plan.plan()["items"]
    left = plan.budget()["left_today"]
    db.q("INSERT INTO ledger (what, cost, base) VALUES ('earlier work', %s, false)", left)
    before = db.q("SELECT * FROM ledger")
    r = _mcp(owner, agent_token, "claim_item", {"id": items[0]["id"]})["structuredContent"]
    assert r["stop"] is True and "Stop" in r["reason"]
    assert db.q("SELECT * FROM ledger") == before
    assert db.val("SELECT status FROM plan_items WHERE id = %s", items[0]["id"]) == "planned"


def test_43_usage_priced_onto_ledger_under_run_and_item(owner, agent_token):
    _leads(1)
    plan.set_cap(100, OWNER)
    item = plan.plan()["items"][0]
    c = _mcp(owner, agent_token, "claim_item", {"id": item["id"]})["structuredContent"]
    r = _mcp(owner, agent_token, "submit_work", {"id": item["id"], "result": {"not_lead": "spam", "usage": USAGE}}
             )["structuredContent"]
    expected = float(records.price("claude-sonnet-5-5", USAGE))
    assert expected == pytest.approx((1500 * 200 + 400 * 1000) / 1_000_000)
    row = db.one("SELECT * FROM ledger")
    assert (row["run_id"], row["plan_item_id"], float(row["cost"]), row["base"]) == (c["run"], item["id"], expected,
                                                                                     False)
    assert (row["model"], row["input_tokens"], row["output_tokens"]) == ("claude-sonnet-5-5", 1500, 400)
    assert float(db.val("SELECT cost FROM runs WHERE id = %s", c["run"])) == expected == r["cost_cents"]


def test_44_no_send_tool_in_pack_and_allow_list_blocks(mcp):
    idents = set(re.findall(r"\b[a-z]+(?:_[a-z0-9]+)+\b", pack_text()))
    assert not [i for i in idents if "send" in i or "forward" in i or i in ("reply", "reply_all")]
    known = set(actions.ACTIONS) | {t for _, t in mailcal.ALLOWED} | {
        "item_id", "waiting_on_us", "input_tokens", "output_tokens", "not_lead", "work_type", "existing_draft",
        "next_step", "expected_close", "company_id", "reply_to", "list_connections"} | set(plan.WORK)
    assert idents <= known, idents - known
    for tool in ("send_message", "send_draft"):
        with pytest.raises(mailcal.MCPError):
            mailcal.adapter().call("gmail", tool, {})
    assert mcp.calls == []


# ---- 45 deploy ---------------------------------------------------------------------------------------------------
def test_45_deploy_dry_run_and_compose():
    env = {**os.environ, "CRM_TEST_CMD": "echo OFFLINE-TESTS-RAN", "PIXELSTAFF_API_KEY": "psk_secret_value",
           "OWNER_EMAIL": "owner@seller.test", "PATH": os.environ["PATH"]}
    out = subprocess.run(["bash", str(APP / "deploy.sh"), "--dry-run"], env=env, capture_output=True, text=True,
                         timeout=60, cwd=APP)
    assert out.returncode == 0, out.stderr
    o = out.stdout
    assert "OFFLINE-TESTS-RAN" in o
    for cmd in ("railway init", "railway add --database postgres", "railway variables --service app",
                "DATABASE_URL=\\$\\{\\{Postgres.DATABASE_URL\\}\\}", "RAILWAY_DOCKERFILE_PATH=Dockerfile",
                "railway up --service app"):
        assert cmd.replace("\\", "") in o.replace("\\", ""), cmd
    assert "psk_secret_value" not in o and "PIXELSTAFF_API_KEY=***" in o
    assert not (APP / "railway.json").exists()
    compose = (APP / "docker-compose.yml").read_text()
    assert "postgres:16" in compose and "condition: service_healthy" in compose and "8000:8000" in compose
    assert "/health" in (APP / "Dockerfile").read_text()
    # the default test command really is the offline suite
    assert "pytest" in (APP / "deploy.sh").read_text()
