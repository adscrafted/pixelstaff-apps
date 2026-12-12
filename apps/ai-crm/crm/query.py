"""Read-only query surface: one SELECT over views in schema crm_ro (no private records, no secret tables or
columns), in a read-only transaction with a timeout and a row cap. Functions are allow-listed; system catalogs,
schema names and escape tricks are refused before the database sees the text."""
from __future__ import annotations

import json
import re

from . import config, model
from .db import q, tx
from .records import Actor, Refused, charge

ROW_CAP = 200
TABLES = ("companies", "people", "deals", "stages", "items", "tasks", "signals", "drafts", "plan_items", "runs",
          "ledger", "outcomes")
FUNCS = {"count", "sum", "avg", "min", "max", "coalesce", "nullif", "lower", "upper", "round", "floor", "ceil",
         "abs", "date_trunc", "extract", "date_part", "now", "length", "trim", "concat", "greatest", "least",
         "to_char", "string_agg", "array_agg", "bool_or", "bool_and", "cast", "age", "current_date", "position",
         "substring", "left", "right", "split_part", "row_number", "rank", "dense_rank", "percentile_cont"}
KEYWORDS_BEFORE_PAREN = {"in", "exists", "as", "over", "filter", "within", "and", "or", "not", "on", "from", "join",
                         "select", "where", "when", "then", "else", "values", "any", "all", "by", "case", "with",
                         "interval", "using", "distinct", "lateral", "between", "is", "like", "ilike"}
FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|lock|vacuum|analyze|"
                       r"set|reset|do|call|execute|prepare|deallocate|listen|notify|unlisten|discard|comment|"
                       r"security|cluster|reindex|refresh|import|load|into|returning|for\s+update|for\s+share|"
                       r"pg_\w*|information_schema|public|crm_ro|current_setting|set_config|dblink\w*|lo_\w+|"
                       r"agent_tokens|sessions|magic_links|settings|connections|privacy_rules|audit|changes|"
                       r"members|jobs|query_to_xml\w*|xml\w*)\b", re.I)
DESCRIBE = ("Read-only tables (Postgres): companies(id, name, domain, status, relationship, summary, industry, size, "
            "location, fit_score, last_activity, created_at); people(id, email, name, title, company_id, role, "
            "left_company, last_activity); deals(id, company_id, person_id, name, stage, status open|won|lost, amount "
            "USD, expected_close, closed_at, next_step, health, waiting_on_us, source, last_activity, created_at); "
            "stages(name, position, kind, win_rate); items(id, kind email|meeting|note|call|form|prep, company_id, "
            "person_id, deal_id, at, direction in|out, subject); tasks(id, kind, title, due, status, company_id, "
            "deal_id); signals(id, type, text, company_id, deal_id, created_at); drafts(id, kind, company_id, deal_id, "
            "subject, status, created_at); plan_items(id, day, work_type, title, chance, worth, estimate, score, "
            "status, actual_cost); runs(id, job, label, status, cost, started_at, ended_at, undone_at); "
            "ledger(id, run_id, what, cost cents, base, at); outcomes(key, label, target, unit). One SELECT only.")


def check(sql: str) -> str:
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        raise Refused("Empty query.")
    if len(s) > 4000:
        raise Refused("Query too long.")
    if re.search(r"--|/\*|\*/|;|\$|\\|\"|`|\bU&|\bE'|::\s*reg\w*|\x00", s, re.I):
        raise Refused("Refused: comments, several statements, quoted identifiers, dollar quotes and escapes are not "
                      "allowed.")
    bare = re.sub(r"'(?:[^']|'')*'", "''", s)          # string contents cannot hide keywords from the checks below
    if not re.match(r"^(select|with)\b", bare, re.I):
        raise Refused("Only one SELECT is allowed.")
    m = FORBIDDEN.search(bare)
    if m:
        raise Refused(f"Refused: {m.group(0)!r} is not allowed in a read-only query.")
    for name in re.findall(r"\b([a-z_][a-z0-9_]*)\s*\(", bare, re.I):
        n = name.lower()
        if n not in FUNCS and n not in KEYWORDS_BEFORE_PAREN and n not in TABLES:
            raise Refused(f"Refused: function {name}() is not on the allow-list.")
    return s


def run(sql: str) -> dict:
    s = check(sql)
    with tx():
        q("SET TRANSACTION READ ONLY")
        q("SET LOCAL statement_timeout = '3s'")
        q("SET LOCAL search_path = crm_ro")
        rows = q(f"SELECT * FROM ({s}) AS answer LIMIT {ROW_CAP + 1}")
    return {"sql": s, "rows": json.loads(json.dumps(rows[:ROW_CAP], default=str)), "truncated": len(rows) > ROW_CAP}


def ask(question: str, actor: Actor, company_ref: str | None = None) -> dict:
    """Plain-language question (paid, user-triggered: charged, not blocked by the cap)."""
    llm = model.client()
    if not llm.available:
        from .jobs import enqueue
        jid = enqueue("ask", {"question": question, "company": company_ref}, status="for_team")
        return {"queued_for_team": jid, "note": "No ANTHROPIC_API_KEY in the app: the question is queued for the "
                                                "Brief Writer in OpenBot, which answers it on its next run."}
    ctx = ""
    if company_ref:
        from .plan import context_text
        ctx = "\nAccount:\n" + context_text(company_ref)
    obj, u1 = llm.json(DESCRIBE + ' Write a query that answers the question. Return {"sql": ..., "chart": '
                       '{"type": "bar|line|none", "x": column, "y": column}}.', f"Question: {question}{ctx}")
    cost = float(u1["cost"])
    try:
        res = run(obj.get("sql") or "")
    except Refused as e:
        res = {"sql": obj.get("sql"), "rows": [], "error": str(e)}
    ans, u2 = llm.json('Answer the question in two sentences from the rows. Return {"answer": ...}.',
                       f"Question: {question}\nRows: {json.dumps(res['rows'][:50])}", model=config.model_cheap(),
                       max_tokens=600)
    cost += float(u2["cost"])
    charge("ask", cost, base=False, model=u1["model"], usage=u1)
    return {"answer": ans.get("answer"), **res, "chart": obj.get("chart"), "cost_cents": round(cost, 4)}
