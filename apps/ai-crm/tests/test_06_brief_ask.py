"""Acceptance tests 27-29: brief and ask."""
from datetime import timedelta

import pytest

from crm import brief, db, query, records
from crm.records import Actor, Refused
from tests.conftest import NOW, OWNER, post

WRITER = Actor("agent", "brief-writer", "write")


def meeting_tomorrow():
    p = records.ensure_person("ana@buyer.test", "Ana")
    db.q("INSERT INTO items (kind, external_id, company_id, person_id, at, subject) VALUES ('meeting', 'e1', %s, %s, "
         "%s, 'Pilot kickoff')", p["company_id"], p["id"], NOW + timedelta(hours=22))


def test_27_brief_headline_and_todays_three():
    meeting_tomorrow()
    db.q("INSERT INTO questions (text) VALUES ('Which plan did they buy last year?')")
    r = brief.run_in_app()                       # no key: a plain headline from the facts
    assert r["headline"].startswith("0 drafts ready, 1 meetings")
    three = r["todays_three"]
    assert three[0]["kind"] == "meeting" and "Pilot kickoff" in three[0]["text"]
    assert three[1]["kind"] == "question" and len(three) == 2
    assert brief.latest()["text"] == r["headline"]


def test_28_headline_number_not_in_facts_replaced():
    meeting_tomorrow()
    r = brief.submit("Huge day: 7 deals worth $250,000 closing!", WRITER)
    assert r["headline_kept"] is False and r["headline"] == brief.plain_headline(brief.facts())
    r = brief.submit("1 meeting tomorrow: prepare for the pilot kickoff.", WRITER)
    assert r["headline_kept"] is True


BAD = ["DELETE FROM deals", "UPDATE deals SET amount = 0", "SELECT * FROM settings", "SELECT * FROM agent_tokens",
       "SELECT * FROM pg_catalog.pg_tables", "SELECT * FROM pg_stat_activity", "SELECT pg_sleep(10)",
       "SELECT 1; DROP TABLE deals", "SELECT * FROM public.deals", "SELECT $$x$$",
       "SELECT U&'\\0041'", "SELECT * FROM information_schema.tables", "SELECT current_setting('server_version')",
       "WITH x AS (DELETE FROM deals RETURNING *) SELECT * FROM x", "SELECT lo_import('/etc/passwd')",
       "SELECT 1 -- hi", "SELECT * FROM deals FOR UPDATE", "SELECT dblink('host=x', 'select 1')",
       "SELECT * FROM \"settings\"", "SELECT E'\\x41'", "SELECT 'a'::regclass", "SELECT * INTO t FROM deals",
       "SELECT set_config('search_path', 'public', true)", "SELECT query_to_xml('select 1', true, true, '')",
       "EXPLAIN SELECT 1", "SELECT * FROM sessions", "SELECT * FROM changes", "select version()"]


@pytest.mark.parametrize("sql", BAD)
def test_29_query_refuses(sql):
    with pytest.raises(Refused):
        query.run(sql)


def test_29_ask_runs_one_read_only_query(llm, owner):
    records.ensure_person("ana@buyer.test")
    hidden = records.ensure_person("x@hidden.test")
    records.add_privacy_rule("domain", "hidden.test", OWNER)
    llm.replies = [{"sql": "SELECT name, domain FROM companies ORDER BY id", "chart": {"type": "none"}},
                   {"answer": "One company: Buyer."}]
    r = post(owner, "ask", {"question": "Which companies do we have?"}).json()
    assert r["answer"] == "One company: Buyer." and [x["domain"] for x in r["rows"]] == ["buyer.test"]
    assert hidden["company_id"] and len(llm.requests) == 2
    assert db.val("SELECT count(*) FROM ledger WHERE what = 'ask' AND NOT base") == 1
    # the model proposing a write gets a refusal, and nothing changes
    llm.replies = [{"sql": "DELETE FROM companies"}, {"answer": "Could not."}]
    r = post(owner, "ask", {"question": "delete everything"}).json()
    assert "error" in r and r["rows"] == [] and db.val("SELECT count(*) FROM companies") == 2
    assert query.run("SELECT count(*) AS n FROM companies WHERE lower(name) LIKE '%delete%'")["rows"] == [{"n": 0}]
