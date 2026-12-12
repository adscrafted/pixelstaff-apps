"""Import from an old CRM: CSV files for companies, people and deals with any column names. A model call maps
columns and stage names from a few sample rows once; the map is saved and reused. Always a dry run first that writes
no records; the real import is one undoable run that keeps the old links and real dates."""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from . import config, model
from .db import js, one, q, tx, val
from .records import (Actor, Refused, bare_domain, charge, finish_run, private_domain, private_email,
                      start_run, write_raw)

OURS = {"companies": ["ext_id", "name", "domain", "industry", "size", "location", "created_at"],
        "people": ["ext_id", "email", "name", "title", "phone", "company", "created_at"],
        "deals": ["ext_id", "name", "company", "person", "stage", "amount", "expected_close", "closed_at",
                  "created_at"]}
SYN = {"id": "ext_id", "record id": "ext_id", "website": "domain", "domain": "domain", "url": "domain",
       "company name": "name", "name": "name", "industry": "industry", "employees": "size", "size": "size",
       "location": "location", "city": "location", "created": "created_at", "create date": "created_at",
       "created at": "created_at", "email": "email", "email address": "email", "full name": "name",
       "job title": "title", "title": "title", "phone": "phone", "company": "company", "company id": "company",
       "account": "company", "deal name": "name", "contact": "person", "contact email": "person", "person": "person",
       "stage": "stage", "deal stage": "stage", "amount": "amount", "value": "amount", "close date": "expected_close",
       "expected close": "expected_close", "closed at": "closed_at", "closed date": "closed_at"}


def _rows(text: str) -> list[dict]:
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(text or ""))]


def _sig(files: dict) -> str:
    return json.dumps({k: sorted(_rows(v)[0].keys()) if _rows(v) else [] for k, v in sorted(files.items()) if v})


def mapping(files: dict) -> tuple[dict, dict]:
    """(map, info). Reuses a saved map for the same headers: no model call."""
    sig = _sig(files)
    saved = (val("SELECT import_maps FROM settings WHERE id = 1") or {}).get(sig)
    if saved:
        return saved, {"model_call": False, "reused": True}
    stages = [r["name"] for r in q("SELECT name FROM stages ORDER BY position")]
    samples = {k: _rows(v)[:3] for k, v in files.items() if v}
    their_stages = sorted({r.get(c, "") for r in _rows(files.get("deals") or "") for c in r if "stage" in c.lower()})
    llm, info = model.client(), {"model_call": False, "reused": False}
    if llm.available:
        obj, usage = llm.json(
            f"Map an old CRM's CSV columns to ours. Our fields: {json.dumps(OURS)}. Our stages: {stages}. "
            'Return {"columns": {"companies": {their column: our field}, "people": {...}, "deals": {...}}, '
            '"stages": {their stage: our stage}}. Leave out columns that fit nothing.',
            json.dumps({"samples": samples, "their_stages": their_stages}), model=config.model_cheap())
        m = {"columns": obj.get("columns") or {}, "stages": obj.get("stages") or {}}
        charge("import mapping", usage["cost"], base=False, ref=f"importmap:{sig}"[:200], model=usage["model"],
               usage=usage)
        info["model_call"] = True
    else:   # no key: a plain header match, said so in the report
        m = {"columns": {k: {c: SYN[c.lower()] for c in (rows[0] if rows else {}) if c.lower() in SYN}
                         for k, rows in samples.items()},
             "stages": {s: next((o for o in stages if o.lower() == s.lower()), None) for s in their_stages}}
        info["note"] = "Mapped by header names (no ANTHROPIC_API_KEY)."
    m["columns"] = {k: {c: f for c, f in v.items() if f in OURS.get(k, [])} for k, v in m["columns"].items()}
    m["stages"] = {s: o for s, o in m["stages"].items() if o in stages}
    q("UPDATE settings SET import_maps = import_maps || %s WHERE id = 1", js({sig: m}))
    return m, info


def _mapped(files: dict, m: dict) -> dict:
    return {k: [{m["columns"].get(k, {}).get(c): v for c, v in r.items() if m["columns"].get(k, {}).get(c)}
                for r in _rows(files.get(k) or "")] for k in OURS}


def _date(v):
    if not v:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(v[:19], fmt)
        except ValueError:
            continue
    return None


def _plan(files: dict, m: dict) -> dict:
    data = _mapped(files, m)
    out = {"companies": [], "people": [], "deals": []}
    left = []
    seen_dom, comp_key = set(), {}
    for i, r in enumerate(data["companies"], 1):
        try:
            d = bare_domain(r.get("domain"))
        except Refused:
            d = None
        if not d:
            left.append({"file": "companies", "row": i, "why": "no website"})
        elif private_domain(d):
            left.append({"file": "companies", "row": i, "why": "private"})
        elif d in seen_dom or val("SELECT 1 FROM companies WHERE lower(domain) = %s AND merged_into IS NULL", d):
            left.append({"file": "companies", "row": i, "why": "duplicate"})
        else:
            seen_dom.add(d)
            out["companies"].append({**r, "domain": d, "row": i})
            for k in (r.get("ext_id"), r.get("name"), d):
                if k:
                    comp_key[k.lower()] = d
    seen_mail, person_key = set(), {}
    for i, r in enumerate(data["people"], 1):
        e = (r.get("email") or "").lower()
        if "@" not in e:
            left.append({"file": "people", "row": i, "why": "no email"})
        elif private_email(e):
            left.append({"file": "people", "row": i, "why": "private"})
        elif e in seen_mail or val("SELECT 1 FROM people WHERE lower(email) = %s AND merged_into IS NULL", e):
            left.append({"file": "people", "row": i, "why": "duplicate"})
        else:
            seen_mail.add(e)
            out["people"].append({**r, "email": e, "row": i,
                                  "company_domain": comp_key.get((r.get("company") or "").lower())})
            for k in (r.get("ext_id"), e, r.get("name")):
                if k:
                    person_key[k.lower()] = e
    for i, r in enumerate(data["deals"], 1):
        comp = comp_key.get((r.get("company") or "").lower())
        pers = person_key.get((r.get("person") or "").lower())
        stage = m["stages"].get(r.get("stage") or "")
        if not comp and not pers:
            left.append({"file": "deals", "row": i, "why": "no company or person"})
        elif r.get("stage") and not stage:
            left.append({"file": "deals", "row": i, "why": f"stage {r.get('stage')!r} has no match"})
        else:
            out["deals"].append({**r, "row": i, "company_domain": comp, "person_email": pers,
                                 "our_stage": stage or "New"})
    return {"would_import": {k: len(v) for k, v in out.items()}, "left_out": left, "stage_map": m["stages"],
            "rows": out}


def run_import(files: dict, actor: Actor, dry_run: bool = True) -> dict:
    if not isinstance(files, dict) or not any(files.get(k) for k in OURS):
        raise Refused("Upload at least one of: companies, people, deals (CSV text).")
    m, info = mapping(files)
    p = _plan(files, m)
    report = {"dry_run": dry_run, **{k: v for k, v in p.items() if k != "rows"}, **info}
    if dry_run:
        return report
    with tx():
        run = start_run("import", actor, "Import from old CRM")
        dom_to_id, mail_to_id = {}, {}
        for r in p["rows"]["companies"]:
            dom_to_id[r["domain"]] = _insert("company", {"name": r.get("name") or r["domain"], "domain": r["domain"],
                                                         "industry": r.get("industry"), "size": r.get("size"),
                                                         "location": r.get("location")}, r, run, actor, "companies")
        for r in p["rows"]["people"]:
            cid = dom_to_id.get(r["company_domain"]) if r["company_domain"] else None
            mail_to_id[r["email"]] = _insert("person", {"email": r["email"], "name": r.get("name"),
                                                        "title": r.get("title"), "phone": r.get("phone"),
                                                        "company_id": cid}, r, run, actor, "people")
        for r in p["rows"]["deals"]:
            cid = dom_to_id.get(r["company_domain"]) if r["company_domain"] else None
            pid = mail_to_id.get(r["person_email"]) if r["person_email"] else None
            if not cid and pid:     # a deal on a free-mail person becomes an account of one person
                cid = val("SELECT company_id FROM people WHERE id = %s", pid)
                if not cid:
                    pe = one("SELECT email, name FROM people WHERE id = %s", pid)
                    cid = _insert("company", {"name": pe["name"] or pe["email"]}, {"ext_id": f"person:{pe['email']}"},
                                  run, actor, "deals")
                    write_raw("person", pid, "company_id", None, cid, actor, run_id=run, source="import")
            st = one("SELECT name, kind FROM stages WHERE name = %s", r["our_stage"])
            closed = _date(r.get("closed_at")) if st["kind"] != "open" else None   # never "now"
            amount = r.get("amount", "").replace(",", "").replace("$", "") or None
            _insert("deal", {"name": r.get("name") or "Imported deal", "company_id": cid, "person_id": pid,
                             "stage": st["name"], "status": st["kind"], "amount": amount,
                             "expected_close": (_date(r.get("expected_close")) or None) and
                             _date(r.get("expected_close")).date(), "closed_at": closed, "source": "import"},
                    r, run, actor, "deals")
        n = sum(report["would_import"].values())
        finish_run(run, f"Imported {n} records; left out {len(p['left_out'])}.")
    return {**report, "run": run}


def _insert(entity: str, values: dict, row: dict, run: int, actor: Actor, file: str) -> int:
    from .records import TABLE
    vals = {k: v for k, v in values.items() if v not in (None, "")}
    created = _date(row.get("created_at"))
    cols = list(vals) + ["ext_id", "created_run"] + (["created_at"] if created else [])
    args = list(vals.values()) + [row.get("ext_id"), run] + ([created] if created else [])
    rid = val(f"INSERT INTO {TABLE[entity]} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
              *args)
    for k, v in vals.items():
        q("INSERT INTO changes (entity, entity_id, field, new, actor, actor_kind, source, run_id) VALUES "
          "(%s, %s, %s, %s, %s, 'import', %s, %s)", entity, rid, k, js(json.loads(json.dumps(v, default=str))),
          actor.label, f"import: {file} row {row.get('row', '?')}", run)
    return rid
