"""One action catalog used by the UI's JSON API, MCP, REST and the CLI.

scope: read (any token), write (read+write tokens), team (the OpenBot team's submit/claim steps: read+write tokens),
people (signed-in person only, never exposed to tokens)."""
from __future__ import annotations

import csv
import io
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from . import auth, brief, config, importer, jobs, observe, organize, plan, query, records, sample
from .db import js, one, q, tx, val
from .records import Actor, Forbidden, NotFound, Refused


@dataclass
class Action:
    name: str
    scope: str
    description: str
    fn: callable
    params: dict = field(default_factory=dict)      # name -> (json type, description, required)

    def schema(self) -> dict:
        return {"type": "object", "properties": {k: {"type": t, "description": d} if t != "any" else {"description": d}
                                                 for k, (t, d, _) in self.params.items()},
                "required": [k for k, (_, _, r) in self.params.items() if r]}


ACTIONS: dict[str, Action] = {}


def action(action_name: str, scope: str, description: str, /, **params):
    def deco(f):
        ACTIONS[action_name] = Action(action_name, scope, description, f, params)
        return f
    return deco


def visible(actor: Actor) -> list[Action]:
    if actor.kind == "person":
        return list(ACTIONS.values())
    ok = {"read"} | ({"write", "team"} if actor.scope == "write" else set())
    return [a for a in ACTIONS.values() if a.scope in ok]


def call(name: str, args: dict | None, actor: Actor):
    a = ACTIONS.get(name)
    if not a:
        raise NotFound(f"No action {name!r}.")
    if actor.kind != "person":
        if a.scope == "people":
            raise Forbidden(f"{name} is for signed-in people only, never for tokens.")
        if a.scope in ("write", "team") and actor.scope != "write":
            raise Forbidden(f"{name} needs a read+write token.")
    args = dict(args or {})
    missing = [k for k, (_, _, r) in a.params.items() if r and args.get(k) in (None, "")]
    if missing:
        raise Refused(f"Missing: {', '.join(missing)}.")
    unknown = set(args) - set(a.params)
    if unknown:
        raise Refused(f"Unknown argument(s): {', '.join(sorted(unknown))}.")
    res = a.fn(actor, **args)
    if actor.kind == "agent" and a.scope != "read":
        records.audit(actor, name, detail={k: v for k, v in args.items() if k in ("entity", "id", "company_id",
                                                                                     "item_id", "run_id")})
    return res


S, I, B, O, A, N = "string", "integer", "boolean", "object", "array", "number"


# ---- read --------------------------------------------------------------------------------------------------------
@action("status", "read", "Setup status and counts.")
def _status(actor):
    s = one("SELECT company_name, domain, what_we_sell, monthly_cap, schedule_on, outcomes_text FROM settings")
    counts = {t: val(f"SELECT count(*) FROM {t} WHERE NOT private AND merged_into IS NULL") for t in
              ("companies", "people")}
    counts["deals"] = val("SELECT count(*) FROM deals WHERE merged_into IS NULL")
    counts["timeline_items"] = val("SELECT count(*) FROM items")
    return {**s, "monthly_cap": s["monthly_cap"] and float(s["monthly_cap"]), "counts": counts,
            "connections": q("SELECT id, kind, address, status, last_sync, last_error FROM connections ORDER BY id"),
            "open_questions": val("SELECT count(*) FROM questions WHERE status = 'open'"),
            "organize_queue": len(organize.queue(100)), "model_in_app": bool(config.env("ANTHROPIC_API_KEY"))}


@action("brief", "read", "Today's brief (the latest one).")
def _brief(actor):
    return brief.latest() or {"note": "No brief yet."}


@action("brief_facts", "read", "The facts the Brief Writer uses: counts, Today's three, changes, spend.")
def _brief_facts(actor):
    return brief.facts()


@action("search", "read", "Search companies, people and deals by name, email or domain.",
        text=(S, "Words to find.", True))
def _search(actor, text):
    t = f"%{text.strip().lower()}%"
    return {"companies": q("SELECT id, name, domain FROM companies WHERE NOT private AND merged_into IS NULL AND "
                           "(lower(name) LIKE %s OR lower(domain) LIKE %s) LIMIT 20", t, t),
            "people": q("SELECT id, name, email, company_id FROM people WHERE NOT private AND merged_into IS NULL AND "
                        "(lower(coalesce(name, '')) LIKE %s OR lower(email) LIKE %s) LIMIT 20", t, t),
            "deals": q("SELECT d.id, d.name, d.stage, d.company_id FROM deals d LEFT JOIN companies c ON c.id = "
                       "d.company_id WHERE d.merged_into IS NULL AND NOT coalesce(c.private, false) AND "
                       "lower(d.name) LIKE %s LIMIT 20", t)}


@action("context", "read", "One account as compact text (deals, people, promises, signals, recent timeline).",
        ref=(S, "Company domain, a person's email, or company id.", True))
def _context(actor, ref):
    return {"text": plan.context_text(ref)}


def record_view(entity: str, rid) -> dict:
    row = records.get(entity, rid)
    out = {"entity": entity, "record": row, "proof": records.proof_of(entity, row["id"]),
           "locks": records.locks_of(entity, row["id"])}
    if entity == "company":
        cid = row["id"]
        out["people"] = q("SELECT id, name, email, title, role, left_company FROM people WHERE company_id = %s AND NOT "
                          "private AND merged_into IS NULL", cid)
        out["deals"] = q("SELECT id, name, stage, status, amount FROM deals WHERE company_id = %s AND merged_into IS "
                         "NULL", cid)
        out["timeline"] = q("SELECT id, kind, at, direction, subject, left(body, 600) AS body FROM items WHERE "
                            "company_id = %s ORDER BY at DESC LIMIT 50", cid)
        out["tasks"] = q("SELECT id, kind, title, due, status, quote FROM tasks WHERE company_id = %s ORDER BY id", cid)
        out["signals"] = q("SELECT id, type, text, quote FROM signals WHERE company_id = %s ORDER BY id DESC", cid)
    return out


@action("record", "read", "One record with the proof for every field (quote, item, who set it, when) and locks.",
        entity=(S, "company, person or deal.", True), id=(I, "Record id.", True))
def _record(actor, entity, id):
    return record_view(entity, id)


@action("list", "read", "List records with an optional filter.",
        entity=(S, "companies, people, deals, tasks, signals, questions, drafts.", True),
        status=(S, "Optional status filter.", False), limit=(I, "Most rows (default 100).", False))
def _list(actor, entity, status=None, limit=100):
    lim = max(1, min(int(limit or 100), 500))
    sqls = {
        "companies": "SELECT id, name, domain, status, relationship, fit_score, last_activity FROM companies WHERE NOT "
                     "private AND merged_into IS NULL AND (%s::text IS NULL OR status = %s) ORDER BY last_activity "
                     "DESC NULLS LAST LIMIT %s",
        "people": "SELECT p.id, p.name, p.email, p.title, p.role, p.company_id, c.name AS company, p.last_activity "
                  "FROM people p LEFT JOIN companies c ON c.id = p.company_id WHERE NOT p.private AND p.merged_into IS "
                  "NULL AND (%s::text IS NULL OR p.role = %s) ORDER BY p.last_activity DESC NULLS LAST LIMIT %s",
        "deals": "SELECT d.id, d.name, d.stage, d.status, d.amount, d.health, d.waiting_on_us, c.name AS company FROM "
                 "deals d LEFT JOIN companies c ON c.id = d.company_id WHERE d.merged_into IS NULL AND NOT "
                 "coalesce(c.private, false) AND (%s::text IS NULL OR d.status = %s) ORDER BY d.id DESC LIMIT %s",
        "tasks": "SELECT t.* FROM tasks t LEFT JOIN companies c ON c.id = t.company_id WHERE NOT coalesce(c.private, "
                 "false) AND (%s::text IS NULL OR t.status = %s) ORDER BY t.due NULLS LAST LIMIT %s",
        "signals": "SELECT s.* FROM signals s LEFT JOIN companies c ON c.id = s.company_id WHERE NOT coalesce("
                   "c.private, false) AND (%s::text IS NULL OR s.type = %s) ORDER BY s.id DESC LIMIT %s",
        "questions": "SELECT * FROM questions WHERE (%s::text IS NULL OR status = %s) ORDER BY id DESC LIMIT %s",
        "drafts": "SELECT d.id, d.kind, d.to_addr, d.subject, d.body, d.status, d.why, d.created_at, d.company_id FROM "
                  "drafts d LEFT JOIN companies c ON c.id = d.company_id WHERE NOT coalesce(c.private, false) AND "
                  "(%s::text IS NULL OR d.status = %s) ORDER BY d.id DESC LIMIT %s",
    }
    if entity not in sqls:
        raise Refused(f"entity is one of {sorted(sqls)}.")
    return {"rows": q(sqls[entity], status, status, lim)}


@action("pipeline", "read", "Open deals by stage with amount per stage and weighted pipeline value.")
def _pipeline(actor):
    cols, total = [], Decimal(0)
    for st in q("SELECT name, win_rate FROM stages WHERE kind = 'open' ORDER BY position"):
        deals = q("SELECT d.id, d.name, d.amount, d.health, d.waiting_on_us, c.name AS company, c.id AS company_id "
                  "FROM deals d LEFT JOIN companies c ON c.id = d.company_id WHERE d.stage = %s AND d.status = 'open' "
                  "AND d.merged_into IS NULL AND NOT coalesce(c.private, false) ORDER BY d.amount DESC NULLS LAST",
                  st["name"])
        amt = sum(Decimal(d["amount"] or 0) for d in deals)
        w = amt * Decimal(st["win_rate"] or 0)
        total += w
        cols.append({"stage": st["name"], "win_rate": float(st["win_rate"] or 0), "amount": float(amt),
                     "weighted": float(w), "deals": deals})
    return {"columns": cols, "weighted_total": float(total)}


@action("plan", "read", "Today's ranked plan with the cut line and what more budget would buy.")
def _plan(actor):
    return plan.plan()


@action("runs", "read", "The work log: recent runs.", limit=(I, "Most rows (default 50).", False))
def _runs(actor, limit=50):
    return {"runs": q("SELECT r.*, (SELECT count(*) FROM changes c WHERE c.run_id = r.id) AS changes FROM runs r "
                      "ORDER BY id DESC LIMIT %s", max(1, min(int(limit or 50), 500)))}


@action("run", "read", "One run: steps, field changes and spend.", id=(I, "Run id.", True))
def _run(actor, id):
    r = one("SELECT * FROM runs WHERE id = %s", int(id))
    if not r:
        raise NotFound("No such run.")
    return {"run": r, "steps": q("SELECT at, text, data FROM run_steps WHERE run_id = %s ORDER BY id", r["id"]),
            "changes": q("SELECT c.entity, c.entity_id, c.field, c.old, c.new, c.quote, c.source, c.undone FROM "
                         "changes c WHERE c.run_id = %s AND NOT EXISTS (SELECT 1 FROM people p WHERE c.entity = "
                         "'person' AND p.id = c.entity_id AND p.private) ORDER BY c.id", r["id"]),
            "spend": q("SELECT what, cost, base, model, input_tokens, output_tokens, at FROM ledger WHERE run_id = %s",
                       r["id"])}


@action("spend", "read", "Budget: cap, month-to-date, base vs ranked, by kind for 30 days, scorecards.")
def _spend(actor):
    return {"budget": plan.budget(),
            "by_kind_30d": q("SELECT what, base, sum(cost) AS cost, count(*) AS n FROM ledger WHERE at >= %s GROUP BY "
                             "what, base ORDER BY 3 DESC", config.now() - timedelta(days=30)),
            "scorecards": q("SELECT * FROM scorecards ORDER BY work_type")}


@action("schema", "read", "Describe the read-only query tables.")
def _schema(actor):
    return {"text": query.DESCRIBE}


@action("query", "read", "Run one read-only SELECT (row cap 200, 3 s timeout).", sql=(S, "One SELECT.", True))
def _query(actor, sql):
    return query.run(sql)


@action("ask", "read", "Plain-language question about the pipeline (paid; charged, not blocked by the cap).",
        question=(S, "The question.", True), account=(S, "Optional: ask about one account (domain/email/id).", False))
def _ask(actor, question, account=None):
    return query.ask(question, actor, account)


@action("instructions", "read", "Standing instructions every agent reads.")
def _instructions(actor):
    return {"instructions": q("SELECT id, text, created_at FROM instructions ORDER BY id")}


@action("team_requests", "read", "Requests people queued for the team (questions asked without an in-app key).")
def _team_requests(actor):
    return {"requests": q("SELECT id, kind, payload, created_at FROM jobs WHERE status = 'for_team' ORDER BY id")}


# ---- agent team --------------------------------------------------------------------------------------------------
@action("next_company", "team", "Take the next company with unread items, with its packet. Empty when none: stop.")
def _next(actor):
    qq = organize.queue(1)
    return {"packet": organize.packet(qq[0]["id"]), "queue_left": len(organize.queue(100))} if qq else {
        "packet": None, "note": "Nothing new. Stop."}


@action("submit_organize", "team", "Submit facts for one company (each with item number + exact quote) and token "
                                   "usage. Answers what was applied and what was refused and why.",
        company_id=(I, "Company id from the packet.", True), facts=(A, "Facts, see packet.how_to_answer.", True),
        upto=(I, "packet.upto: items up to here are marked read.", False),
        usage=(O, "{model, input_tokens, output_tokens}.", False), key=(S, "Idempotency key.", False))
def _submit_org(actor, company_id, facts, upto=None, usage=None, key=None):
    return organize.submit(company_id, facts, actor, upto=upto, usage=usage, key=key)


@action("claim_item", "team", "Claim a plan item. Returns its context, or stop=true when the day's budget is used.",
        id=(I, "Plan item id.", True))
def _claim(actor, id):
    return plan.claim(id, actor)


@action("submit_work", "team", "Submit a plan item's result: draft {to, subject, body}, prep, fit {score, reasons}, "
                               "not_lead, question {text, context}, playbook, usage.",
        id=(I, "Plan item id.", True), result=(O, "The result object.", True))
def _submit_work(actor, id, result):
    return plan.submit_work(id, result, actor)


@action("submit_brief", "team", "Submit the brief headline (numbers must come from brief_facts) and notes.",
        headline=(S, "One sentence.", True), notes=(S, "What it learned, optional.", False),
        usage=(O, "{model, input_tokens, output_tokens}.", False))
def _submit_brief(actor, headline, notes=None, usage=None):
    return brief.submit(headline, actor, notes, usage)


@action("answer_team_request", "team", "Answer a queued request (for example a question asked in the Ask box).",
        id=(I, "Request id.", True), answer=(S, "The answer.", True))
def _answer_req(actor, id, answer):
    r = one("UPDATE jobs SET status = 'done', note = %s, ended_at = now() WHERE id = %s AND status = 'for_team' "
            "RETURNING id", str(answer)[:4000], int(id))
    if not r:
        raise NotFound("No open request with that id.")
    return {"answered": r["id"]}


# ---- write -------------------------------------------------------------------------------------------------------
@action("update_record", "write", "Change one field. Agents need proof: item_id + exact quote, or a source sentence.",
        entity=(S, "company, person or deal.", True), id=(I, "Record id.", True), field=(S, "Field name.", True),
        value=("any", "New value.", True), item_id=(I, "Item the quote is from.", False),
        quote=(S, "Exact words from that item.", False), source=(S, "Proof sentence when there is no item.", False),
        lock=(B, "Lock the field after writing.", False))
def _update(actor, entity, id, field, value, item_id=None, quote=None, source=None, lock=None):
    with tx():
        run = records.start_run("edit", actor, f"Edit {entity} {id} {field}") if actor.kind != "person" else None
        res = records.set_field(entity, id, field, value, actor, run_id=run, item_id=item_id, quote=quote,
                                source=source, lock=lock)
        if run:
            records.finish_run(run, f"{field} changed")
    return res


@action("unlock_field", "write", "Remove a lock (people only; agents are refused).",
        entity=(S, "company, person or deal.", True), id=(I, "Record id.", True), field=(S, "Field.", True))
def _unlock(actor, entity, id, field):
    return records.unlock_field(entity, id, field, actor)


@action("lock_field", "people", "Lock a field so the app, imports and agents never change it.",
        entity=(S, "company, person or deal.", True), id=(I, "Record id.", True), field=(S, "Field.", True))
def _lock(actor, entity, id, field):
    return records.lock_field(entity, id, field, actor)


@action("create_record", "write", "Create a company (domain), person (email) or deal (company_id, name).",
        entity=(S, "company, person or deal.", True), fields=(O, "Field values.", True),
        source=(S, "Proof sentence (agents).", False))
def _create(actor, entity, fields, source=None):
    if actor.kind != "person" and not (source or "").strip():
        raise Refused("Agents need a source sentence to create a record.")
    src = source or f"typed by {actor.name}"
    with tx():
        run = records.start_run("create", actor, f"Create {entity}")
        if entity == "company":
            d = records.bare_domain(fields.get("domain"))
            if records.private_domain(d):
                raise Forbidden("That domain is on the privacy list.")
            if val("SELECT 1 FROM companies WHERE lower(domain) = %s AND merged_into IS NULL", d):
                raise Refused("A company with that domain exists.")
            rid = val("INSERT INTO companies (name, domain, created_run) VALUES (%s, %s, %s) RETURNING id",
                      fields.get("name") or d, d, run)
        elif entity == "person":
            e = str(fields.get("email") or "").strip().lower()
            if "@" not in e:
                raise Refused("A person needs an email address.")
            if records.private_email(e):
                raise Forbidden("That person is on the privacy list.")
            if val("SELECT 1 FROM people WHERE lower(email) = %s AND merged_into IS NULL", e):
                raise Refused("A person with that email exists.")
            rid = records.ensure_person(e, fields.get("name"), run_id=run)["id"]
        elif entity == "deal":
            c = records.get("company", fields.get("company_id"), for_write=True)
            rid = val("INSERT INTO deals (company_id, name, source, created_run) VALUES (%s, %s, %s, %s) RETURNING id",
                      c["id"], fields.get("name") or f"{c['name']} deal",
                      "manual" if actor.kind == "person" else "outbound", run)
        else:
            raise Refused("entity is company, person or deal.")
        for k, v in fields.items():
            if k in records.FIELDS[entity] and k not in ("domain",) and v not in (None, ""):
                records.set_field(entity, rid, k, v, actor, run_id=run, source=src,
                                  lock=None if actor.kind == "person" else False)
        records.finish_run(run, f"Created {entity} {rid}")
    return {"entity": entity, "id": rid, "run": run}


@action("add_note", "write", "Add a note or call to an account's timeline.",
        ref=(S, "Company domain, person email or company id.", True), text=(S, "The note.", True),
        kind=(S, "note or call (default note).", False))
def _note(actor, ref, text, kind="note"):
    if kind not in ("note", "call"):
        raise Refused("kind is note or call.")
    s = str(ref).strip().lower()
    pid = None
    if "@" in s:
        p = one("SELECT * FROM people WHERE lower(email) = %s AND merged_into IS NULL", s)
        if not p:
            p = records.ensure_person(s) if not records.private_email(s) else None
        if not p or p["private"]:
            raise Forbidden("That person is on the privacy list.")
        pid, cid = p["id"], p["company_id"]
    else:
        cid = records.get("company", s, for_write=True)["id"] if s.isdigit() else val(
            "SELECT id FROM companies WHERE lower(domain) = %s AND NOT private AND merged_into IS NULL",
            records.bare_domain(s))
        if not cid:
            raise NotFound(f"No account {ref}.")
    iid = val("INSERT INTO items (kind, external_id, company_id, person_id, at, direction, subject, body, meta) VALUES "
              "(%s, %s, %s, %s, %s, NULL, %s, %s, %s) RETURNING id", kind, f"{kind}:{secrets.token_hex(8)}", cid, pid,
              config.now(), f"{kind.title()} by {actor.label}", str(text)[:20000], js({"by": actor.label}))
    return {"item": iid}


@action("create_task", "write", "Create a to-do.", title=(S, "What to do.", True), due=(S, "YYYY-MM-DD.", False),
        company_id=(I, "Account.", False), deal_id=(I, "Deal.", False))
def _task(actor, title, due=None, company_id=None, deal_id=None):
    if company_id:
        records.get("company", company_id, for_write=True)
    tid = val("INSERT INTO tasks (kind, title, due, company_id, deal_id, source) VALUES ('todo', %s, %s, %s, %s, %s) "
              "RETURNING id", title[:300], organize._date(due), company_id, deal_id, actor.label)
    return {"task": tid}


@action("complete_task", "write", "Mark a task or promise done.", id=(I, "Task id.", True))
def _done(actor, id):
    r = one("UPDATE tasks SET status = 'done' WHERE id = %s RETURNING id", int(id))
    if not r:
        raise NotFound("No such task.")
    return {"done": r["id"]}


@action("answer_question", "write", "Answer or dismiss a question for the user.", id=(I, "Question id.", True),
        answer=(S, "The answer; empty with dismiss.", False), dismiss=(B, "Dismiss instead.", False))
def _answer(actor, id, answer=None, dismiss=False):
    r = one("UPDATE questions SET status = %s, answer = %s WHERE id = %s RETURNING id",
            "dismissed" if dismiss else "answered", answer, int(id))
    if not r:
        raise NotFound("No such question.")
    return {"question": r["id"], "status": "dismissed" if dismiss else "answered"}


@action("add_instruction", "write", "Add a standing instruction every agent reads.", text=(S, "The rule.", True))
def _instr(actor, text):
    return {"instruction": val("INSERT INTO instructions (text) VALUES (%s) RETURNING id", text[:1000])}


@action("remove_instruction", "write", "Remove a standing instruction.", id=(I, "Instruction id.", True))
def _rminstr(actor, id):
    q("DELETE FROM instructions WHERE id = %s", int(id))
    return {"removed": int(id)}


@action("set_outcomes", "write", "Set the outcomes sentence. Rules in it become standing instructions.",
        text=(S, "E.g. '10 qualified meetings a month, no deal sits idle more than a week'.", True),
        parsed=(A, "Optional pre-parsed outcomes [{key, target}]; unknown keys are dropped.", False))
def _outcomes(actor, text, parsed=None):
    return plan.set_outcomes(text, actor, parsed)


@action("set_monthly_cap", "write", "Set the monthly AI spend cap in US dollars (0 = base spend only).",
        dollars=(N, "Dollars per month.", True))
def _cap(actor, dollars):
    return plan.set_cap(dollars, actor)


@action("run_job", "write", "Queue a job now: observe, organize (needs the in-app key) or brief.",
        kind=(S, "observe, organize or brief.", True))
def _job(actor, kind):
    if kind not in ("observe", "organize", "brief"):
        raise Refused("kind is observe, organize or brief.")
    if kind == "organize" and not config.env("ANTHROPIC_API_KEY"):
        return {"queued_for_team": True, "note": "No ANTHROPIC_API_KEY in the app: the OpenBot team does this on its "
                                                 "next routine run."}
    return {"job": jobs.enqueue(kind, {})}


@action("run_items_now", "write", "Run chosen plan items now (charged, not blocked by the cap).",
        ids=(A, "Plan item ids.", True))
def _now(actor, ids):
    res = plan.request_now(ids, actor)
    if config.env("ANTHROPIC_API_KEY"):
        res["job"] = jobs.enqueue("work", {"ids": res["requested"]})
    else:
        res["note"] = "Queued for the Deal Desk: it works requested items first on its next run."
    return res


@action("enrich_person", "write", "Fill a person's title and company facts from an enrichment provider.",
        email=(S, "Person's email.", True))
def _enrich(actor, email):
    return {"configured": False, "note": "No enrichment provider is configured (v1 ships provider 'none')."}


@action("merge", "write", "Merge two duplicate companies or people (undoable).",
        entity=(S, "company or person.", True), keep=(I, "Id to keep.", True), other=(I, "Id merged into it.", True))
def _merge(actor, entity, keep, other):
    return records.merge(entity, keep, other, actor)


@action("undo", "write", "Undo an automated run once.", run_id=(I, "Run id.", True))
def _undo(actor, run_id):
    return records.undo_run(run_id, actor)


@action("set_draft_status", "write", "Mark a draft sent (a person sent it), discarded or local.",
        id=(I, "Draft id.", True), status=(S, "sent, discarded or local.", True))
def _draft_status(actor, id, status):
    return plan.set_draft_status(id, status, actor)


# ---- people only -------------------------------------------------------------------------------------------------
@action("privacy_list", "people", "The privacy list.")
def _plist(actor):
    return {"rules": q("SELECT id, kind, value, created_at FROM privacy_rules ORDER BY id")}


@action("privacy_add", "people", "Add a person (email) or domain to the privacy list; purges what is stored.",
        kind=(S, "email or domain.", True), value=(S, "Address or domain.", True))
def _padd(actor, kind, value):
    return records.add_privacy_rule(kind, value, actor)


@action("privacy_remove", "people", "Remove a privacy rule.", id=(I, "Rule id.", True))
def _prm(actor, id):
    return records.remove_privacy_rule(id, actor)


@action("token_create", "people", "Create an agent token (crm_..., shown once).", name=(S, "Name.", True),
        scope=(S, "read or write (read+write).", True))
def _tc(actor, name, scope):
    return auth.create_token(name, scope, actor)


@action("token_revoke", "people", "Revoke an agent token.", name=(S, "Name.", True))
def _tr(actor, name):
    return auth.revoke_token(name, actor)


@action("token_list", "people", "Agent tokens (no secrets).")
def _tl(actor):
    return {"tokens": auth.list_tokens()}


@action("connect", "people", "Connect a mailbox or calendar through PixelStaff: returns a sign-in link.",
        kind=(S, "mail or calendar.", True))
def _connect(actor, kind):
    mid = val("SELECT id FROM members WHERE email = %s", actor.name)
    return observe.connect(kind, mid)


@action("refresh_connections", "people", "Check pending connections (turns them active once signed in).")
def _refresh(actor):
    return {"activated": observe.refresh_pending()}


@action("disconnect", "people", "Stop using a connection. The Google grant stays on your PixelStaff account; remove "
                                "it there.", id=(I, "Connection id.", True))
def _disconnect(actor, id):
    q("UPDATE connections SET status = 'revoked' WHERE id = %s", int(id))
    return {"revoked": int(id), "note": "Remove the Google grant in your PixelStaff account if you no longer want it."}


SETTABLE = {"company_name", "domain", "what_we_sell", "slack_url", "idle_days", "meeting_worth", "base_daily_estimate",
            "connector_call_cents", "timezone"}


@action("settings", "people", "Read settings (no secrets).")
def _settings(actor):
    s = one("SELECT * FROM settings WHERE id = 1")
    for k in ("admin_token_hash", "import_maps"):
        s.pop(k, None)
    s["webhook_secret"] = "set" if s["webhook_secret"] else None
    return s


@action("settings_set", "people", "Change settings: company_name, domain, what_we_sell, slack_url, idle_days, "
                                  "meeting_worth (cents), base_daily_estimate (cents), connector_call_cents.",
        values=(O, "Field values.", True))
def _settings_set(actor, values):
    bad = set(values) - SETTABLE
    if bad:
        raise Refused(f"Not settable here: {', '.join(sorted(bad))}.")
    v = dict(values)
    if "domain" in v:
        v["domain"] = records.bare_domain(v["domain"])
    if v.get("slack_url") and not str(v["slack_url"]).startswith("https://hooks.slack.com/"):
        raise Refused("slack_url must be a Slack incoming webhook (https://hooks.slack.com/...).")
    for k, x in v.items():
        q(f"UPDATE settings SET {k} = %s WHERE id = 1", x)
    return {"saved": sorted(v)}


@action("webhook_rotate", "people", "Make a new lead-webhook secret (the old URL stops working).")
def _whr(actor):
    s = secrets.token_urlsafe(24)
    q("UPDATE settings SET webhook_secret = %s WHERE id = 1", s)
    return {"path": f"/in/{s}", "note": "Shown once."}


@action("schedule", "people", "Turn the hourly schedule on or off. On needs confirm=true after seeing the cost.",
        on=(B, "On or off.", True), confirm=(B, "Yes, after seeing the monthly cost.", False))
def _schedule(actor, on, confirm=False):
    b = plan.budget()
    if on and not confirm:
        return {"needs_yes": True, "base_month_cents": b["base_month"], "monthly_cap_cents": b["monthly_cap"],
                "note": f"Base spend is about ${b['base_month'] / 100:.2f} a month plus ranked work up to the cap. "
                        "Call again with confirm=true to turn the schedule on."}
    q("UPDATE settings SET schedule_on = %s WHERE id = 1", bool(on))
    return {"schedule_on": bool(on)}


@action("backfill", "people", "Read further back. Shows the estimate first; confirm=true starts it.",
        months=(I, "Months back (1-24).", True), confirm=(B, "Yes, after seeing the estimate.", False))
def _backfill(actor, months, confirm=False):
    m = max(1, min(int(months), 24))
    boxes = val("SELECT count(*) FROM connections WHERE kind = 'mail' AND status = 'active'") or 0
    per = Decimal(val("SELECT connector_call_cents FROM settings WHERE id = 1"))
    calls = boxes * m * 30 * 6        # rough: about 6 connector calls per mailbox-day of mail
    est = {"months": m, "mailboxes": boxes, "connector_calls_estimate": calls,
           "cost_cents_estimate": float(per * calls) + float(Decimal(boxes * m * 30) * Decimal("0.5")),
           "note": "Estimate covers reading plus organizing the extra mail."}
    if not confirm:
        return {"needs_yes": True, **est}
    q("UPDATE settings SET backfill_months = %s WHERE id = 1", m)
    return {**est, "job": jobs.enqueue("backfill", {"months": m})}


@action("sample", "people", "Load or clear sample data.", do=(S, "load or clear.", True))
def _sample(actor, do):
    if do not in ("load", "clear"):
        raise Refused("do is load or clear.")
    return sample.load() if do == "load" else sample.clear()


@action("import_csv", "people", "Import from an old CRM. Dry run unless confirm=true.",
        files=(O, "{companies, people, deals}: CSV text each.", True), confirm=(B, "Do the real import.", False))
def _import(actor, files, confirm=False):
    return importer.run_import(files, Actor("import", "import"), dry_run=not confirm)


# ---- export ------------------------------------------------------------------------------------------------------
def safe_cell(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def export_csv() -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["type", "id", "name", "email_or_domain", "company", "title_or_stage", "status", "amount", "updated"])
    for c in q("SELECT id, name, domain, status, last_activity FROM companies WHERE NOT private AND merged_into IS NULL "
               "ORDER BY id"):
        w.writerow(map(safe_cell, ["company", c["id"], c["name"], c["domain"], "", "", c["status"], "",
                                   c["last_activity"]]))
    for p in q("SELECT p.id, p.name, p.email, c.name AS company, p.title, p.last_activity FROM people p LEFT JOIN "
               "companies c ON c.id = p.company_id WHERE NOT p.private AND p.merged_into IS NULL ORDER BY p.id"):
        w.writerow(map(safe_cell, ["person", p["id"], p["name"], p["email"], p["company"], p["title"], "", "",
                                   p["last_activity"]]))
    for d in q("SELECT d.id, d.name, c.name AS company, d.stage, d.status, d.amount, d.last_activity FROM deals d "
               "LEFT JOIN companies c ON c.id = d.company_id WHERE d.merged_into IS NULL AND NOT coalesce(c.private, "
               "false) ORDER BY d.id"):
        w.writerow(map(safe_cell, ["deal", d["id"], d["name"], "", d["company"], d["stage"], d["status"], d["amount"],
                                   d["last_activity"]]))
    return out.getvalue()
