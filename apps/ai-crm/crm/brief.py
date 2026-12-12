"""Morning brief. Code gathers the facts and Today's three; the headline is model-written (Brief Writer or in-app)
and code-checked: a number that is not in the facts drops it for a plain headline."""
from __future__ import annotations

import json
import re
from datetime import timedelta

import httpx

from . import config, model
from .db import js, one, q, tx, val
from .records import Actor, charge_usage, finish_run, start_run


def facts() -> dict:
    now = config.now()
    meetings = q("SELECT i.id, i.subject, i.at, c.name AS company FROM items i LEFT JOIN companies c ON c.id = i.company_id "
                 "WHERE i.kind = 'meeting' AND i.at > %s AND i.at <= %s AND NOT coalesce(c.private, false) ORDER BY i.at",
                 now, now + timedelta(hours=36))
    drafts = q("SELECT d.id, d.subject, d.to_addr, d.kind, coalesce(p.score, 0) AS score FROM drafts d LEFT JOIN "
               "plan_items p ON p.id = d.plan_item_id LEFT JOIN companies c ON c.id = d.company_id WHERE "
               "d.status IN ('local', 'mailbox') AND NOT coalesce(c.private, false) ORDER BY score DESC, d.id")
    questions = q("SELECT id, text FROM questions WHERE status = 'open' ORDER BY id")
    since = now - timedelta(days=1)
    changed = {r["entity"]: r["n"] for r in q("SELECT entity, count(DISTINCT entity_id) AS n FROM changes WHERE at >= %s "
                                              "AND NOT undone GROUP BY entity", since)}
    new_items = val("SELECT count(*) FROM items WHERE created_at >= %s AND kind IN ('email', 'meeting', 'form')", since)
    runs = q("SELECT job, count(*) AS n FROM runs WHERE started_at >= %s AND undone_at IS NULL GROUP BY job", since)
    spent = float(val("SELECT coalesce(sum(cost), 0) FROM ledger WHERE at >= %s", since))
    pb = one("SELECT version, created_at FROM playbooks WHERE created_at >= %s ORDER BY version DESC LIMIT 1", since)
    three = [{"kind": "meeting", "text": f"Attend {m['subject'] or 'meeting'} ({m['company'] or ''}) at "
                                         f"{m['at'].astimezone(config.tz()):%a %H:%M}", "ref": m["id"]} for m in meetings]
    three += [{"kind": "draft", "text": f"Send the draft to {d['to_addr']}: {d['subject']}", "ref": d["id"]}
              for d in drafts]
    three += [{"kind": "question", "text": f"Answer: {x['text']}", "ref": x["id"]} for x in questions]
    return {"meetings_36h": len(meetings), "drafts_ready": len(drafts), "open_questions": len(questions),
            "new_items": new_items, "records_changed": sum(changed.values()), "changed": changed,
            "runs": {r["job"]: r["n"] for r in runs}, "spent_24h_cents": round(spent, 2),
            "learned": f"Playbook v{pb['version']}" if pb else None, "todays_three": three[:3],
            "questions": questions}


def plain_headline(f: dict) -> str:
    return (f"{f['drafts_ready']} drafts ready, {f['meetings_36h']} meetings in the next 36 hours, "
            f"{f['open_questions']} questions for you.")


def _numbers(v) -> set[str]:
    return {n.replace(",", "").rstrip(".").lstrip("0") or "0" for n in re.findall(r"\d[\d,.]*", json.dumps(v, default=str))}


def checked_headline(headline: str | None, f: dict) -> tuple[str, bool]:
    h = (headline or "").strip().replace("\n", " ")[:300]
    if not h or not _numbers(h) <= _numbers(f):
        return plain_headline(f), False
    return h, True


def submit(headline: str | None, actor: Actor, notes: str | None = None, usage=None) -> dict:
    f = facts()
    h, kept = checked_headline(headline, f)
    day = config.today()
    with tx():
        run = start_run("brief", actor, f"Brief {day}")
        body = {**f, "headline": h, "headline_from_model": kept, "notes": (notes or "")[:4000]}
        q("INSERT INTO briefs (day, text, body, run_id) VALUES (%s, %s, %s, %s) ON CONFLICT (day) DO UPDATE SET "
          "text = EXCLUDED.text, body = EXCLUDED.body, run_id = EXCLUDED.run_id, created_at = now()",
          day, h, js(json.loads(json.dumps(body, default=str))), run)
        charge_usage("brief", usage, base=True, run_id=run, ref=f"brief:{run}")
        finish_run(run, "Brief written" + ("" if kept else " (headline replaced: a number was not in the facts)"))
    deliver(h, f)
    return {"run": run, "headline": h, "headline_kept": kept, "todays_three": f["todays_three"]}


def deliver(headline: str, f: dict) -> None:
    text = headline + "\n" + "\n".join(f"- {t['text']}" for t in f["todays_three"])
    url = val("SELECT slack_url FROM settings WHERE id = 1")
    try:
        if url and url.startswith("https://hooks.slack.com/"):
            httpx.post(url, json={"text": text}, timeout=10)
        if config.env("RESEND_API_KEY") and config.owner_emails() and config.env("BRIEF_EMAIL", "on") == "on":
            from .auth import send_mail
            for e in config.owner_emails():
                send_mail(e, "Your morning brief", text)
    except httpx.HTTPError:
        pass       # delivery is best effort; the brief is stored either way


def latest() -> dict | None:
    return one("SELECT day, text, body FROM briefs ORDER BY day DESC LIMIT 1")


def run_in_app() -> dict:
    f, llm = facts(), model.client()
    headline, usage = None, None
    if llm.available:
        obj, usage = llm.json("Write a one-sentence headline for a sales team's morning brief. Use only numbers that "
                              "appear in the facts.", json.dumps(f, default=str), model=config.model_cheap(),
                              max_tokens=400)
        headline = obj.get("headline")
    return submit(headline, Actor("app", "in-app model"), usage=usage)
