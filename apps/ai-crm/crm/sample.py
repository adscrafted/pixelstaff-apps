"""Sample data: a made-up seller and six made-up buyer accounts (reserved .example domains), so every page shows
something before anything is connected. Clearing removes only sample rows."""
from __future__ import annotations

from datetime import timedelta

from . import config
from .db import js, q, tx, val
from .plan import set_outcomes
from .records import Actor

ME = Actor("app", "sample")
BUYERS = [  # company, domain, person, email, title, role, deal, stage, amount, waiting, last mail (days ago)
    ("Brightpeak Foods", "brightpeak.example", "Mara Quinn", "mara@brightpeak.example", "Head of Supply Chain",
     "champion", "Brightpeak forecasting pilot", "Proposal", 24000, True, 2),
    ("Harborline Outfitters", "harborline.example", "Tomas Reyes", "tomas@harborline.example", "COO",
     "decision maker", "Harborline annual plan", "Negotiation", 48000, False, 9),
    ("Cobalt & Pine", "cobaltpine.example", "Ines Ward", "ines@cobaltpine.example", "Ops Manager", "user",
     "Cobalt & Pine starter", "Qualified", 9000, False, 1),
    ("Northgate Pet Supply", "northgate.example", "Dev Patel", "dev@northgate.example", "Founder", "decision maker",
     "Northgate rollout", "Meeting held", 15000, False, 12),
    ("Saltmarsh Coffee", "saltmarsh.example", "Lena Fox", "lena@saltmarsh.example", "Buyer", "influencer",
     "Saltmarsh trial", "Won", 6000, False, 20),
    ("Orchard Row Goods", "orchardrow.example", "Sam Okafor", "sam@orchardrow.example", "Director of Planning",
     "blocker", "Orchard Row expansion", "Lost", 30000, False, 30),
]


def load() -> dict:
    now = config.now()
    with tx():
        q("UPDATE settings SET company_name = coalesce(company_name, 'Larkspur Analytics'), what_we_sell = "
          "coalesce(what_we_sell, 'Inventory forecasting software for consumer brands') WHERE id = 1")
        for (cname, dom, pname, email, title, role, deal, stage, amount, waiting, ago) in BUYERS:
            if val("SELECT 1 FROM companies WHERE domain = %s", dom):
                continue
            at = now - timedelta(days=ago)
            cid = val("INSERT INTO companies (name, domain, status, relationship, summary, last_activity, sample) "
                      "VALUES (%s, %s, %s, %s, %s, %s, true) RETURNING id", cname, dom,
                      "customer" if stage == "Won" else "open", "customer" if stage == "Won" else "prospect",
                      f"{cname} plans inventory by hand and wants forecasts per store.", at)
            pid = val("INSERT INTO people (email, name, title, role, company_id, last_activity, sample) VALUES "
                      "(%s, %s, %s, %s, %s, %s, true) RETURNING id", email, pname, title, role, cid, at)
            kind = val("SELECT kind FROM stages WHERE name = %s", stage)
            did = val("INSERT INTO deals (company_id, person_id, name, stage, status, amount, closed_at, next_step, "
                      "waiting_on_us, source, last_activity, sample) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, "
                      "'inbound', %s, true) RETURNING id", cid, pid, deal, stage, kind, amount,
                      at if kind != "open" else None, "Send the pricing sheet" if waiting else "Agree next call",
                      waiting, at)
            body = (f"Hi, thanks for the demo. Our budget is about ${amount:,} this year. Could you send the pricing "
                    f"sheet by Friday?" if waiting else "Thanks, let's keep talking next month.")
            iid = val("INSERT INTO items (kind, external_id, company_id, person_id, deal_id, at, direction, subject, "
                      "body, participants, read_at, sample) VALUES ('email', %s, %s, %s, %s, %s, 'in', %s, %s, %s, "
                      "now(), true) RETURNING id", f"sample:{dom}:1", cid, pid, did, at, f"Re: {deal}", body, [email])
            for f, v in (("stage", stage), ("amount", amount), ("title", title)):
                q("INSERT INTO changes (entity, entity_id, field, new, actor, actor_kind, item_id, quote, source) "
                  "VALUES (%s, %s, %s, %s, 'app', 'app', %s, %s, 'sample data')", "person" if f == "title" else "deal",
                  pid if f == "title" else did, f, js(v), iid, body[:60])
            if waiting:
                q("INSERT INTO tasks (kind, title, due, company_id, person_id, deal_id, item_id, quote, sample) VALUES "
                  "('promise', 'Send the pricing sheet', %s, %s, %s, %s, %s, 'send the pricing sheet', true)",
                  config.today() + timedelta(days=1), cid, pid, did, iid)
                q("INSERT INTO signals (type, text, company_id, deal_id, item_id, quote, dedupe, sample) VALUES "
                  "('budget', %s, %s, %s, %s, %s, %s, true) ON CONFLICT DO NOTHING", f"Budget about ${amount:,}", cid,
                  did, iid, f"budget is about ${amount:,}", f"sample:budget:{dom}")
            if stage == "Qualified":
                q("INSERT INTO items (kind, external_id, company_id, person_id, at, subject, participants, meta, sample)"
                  " VALUES ('meeting', %s, %s, %s, %s, 'Cobalt & Pine: forecasting walkthrough', %s, %s, true)",
                  f"sample:{dom}:meeting", cid, pid, now + timedelta(hours=20), [email],
                  js({"end": (now + timedelta(hours=21)).isoformat(), "moves": 0}))
        filled = {}
        if not val("SELECT count(*) FROM outcomes"):
            set_outcomes("10 qualified meetings a month, no deal sits idle more than a week", ME)
            q("UPDATE outcomes SET sample = true")
            filled["outcomes"] = True
        if val("SELECT monthly_cap FROM settings WHERE id = 1") is None:
            q("UPDATE settings SET monthly_cap = 3000 WHERE id = 1")
            filled["monthly_cap_cents"] = 3000
    return {"loaded": len(BUYERS), **filled}


def clear() -> dict:
    with tx():
        n = {}
        for t in ("items", "tasks", "signals", "deals", "people", "companies"):
            n[t] = len(q(f"DELETE FROM {t} WHERE sample RETURNING 1 AS x"))
        q("DELETE FROM outcomes WHERE sample")
        q("DELETE FROM plan_items p WHERE (entity = 'deal' AND NOT EXISTS (SELECT 1 FROM deals d WHERE d.id = "
          "p.entity_id)) OR (entity = 'person' AND NOT EXISTS (SELECT 1 FROM people x WHERE x.id = p.entity_id)) OR "
          "(entity = 'item' AND NOT EXISTS (SELECT 1 FROM items i WHERE i.id = p.entity_id))")
    return {"removed": n}
