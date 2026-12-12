"""In-app worker for plan items (used for "run now" when ANTHROPIC_API_KEY is set). It does what the Deal Desk and
Coach agents do: claim, ask the model for one JSON object, submit. Same rules: drafts only, budget stops it."""
from __future__ import annotations

import json

from . import config, model, plan
from .records import Actor

ME = Actor("app", "in-app model")
ASK = {
    "lead_reply": 'Judge fit and draft a reply. Return {"fit": {"score": 0-100, "reasons": [..]}, "not_lead": null or '
                  '"vendor pitch|job seeker|spam|other: why", "draft": {"subject": .., "body": ..} or null}.',
    "follow_up": 'Write one email draft that moves the deal. If it needs a fact only a person has, return a question '
                 'instead and mark the spot with [ASK]. Return {"draft": {"subject": .., "body": ..}} or '
                 '{"question": {"text": .., "context": ..}}.',
    "meeting_prep": 'Write a one-page meeting prep. Return {"prep": {"Goal": .., "People": .., "Where we are": .., '
                    '"Open objections": .., "Open promises": .., "Questions to ask": .., "Risks": ..}}.',
    "win_loss": 'Update the playbook from the closed deals: who buys, what wins, common objections, typical days to '
                'close. Return {"playbook": "markdown"}.',
}


def run_items(ids: list) -> dict:
    llm, out = model.client(), []
    for i in ids:
        c = plan.claim(i, ME)
        if c.get("stop") or c.get("done"):
            out.append({"item": i, **c})
            continue
        if c.get("existing_draft"):
            res = {"draft": c["existing_draft"]}
            usage = None
        else:
            wt = c["item"]["work_type"]
            res, usage = llm.json(f"You work a small sales team's CRM. Never send anything: drafts only. {ASK[wt]}",
                                  json.dumps({k: v for k, v in c.items() if k not in ("run",)}, default=str),
                                  model=config.model_smart())
        out.append(plan.submit_work(i, {**res, "usage": usage}, ME))
    return {"items": out}


def run_today() -> dict:
    """Work today's plan top-down until the app says the budget is used."""
    p, done = plan.plan(), []
    for it in p["items"]:
        if it["line"] != "above":
            continue
        r = run_items([it["id"]])["items"][0]
        done.append(r)
        if r.get("stop"):
            break
    return {"items": done}
