"""Records and the rules that guard them: proof for every value, locks, the change log (which is also the undo log),
runs, the spend ledger, merge, undo and the privacy list. Every write path in the app goes through here."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from . import config
from .db import js, one, q, tx, val


class Refused(Exception):
    status = 400


class NotFound(Refused):
    status = 404


class Forbidden(Refused):
    status = 403


@dataclass
class Actor:
    kind: str          # person | agent | app | import
    name: str
    scope: str = "write"

    @property
    def label(self) -> str:
        return {"person": f"person:{self.name}", "agent": f"agent:{self.name}"}.get(self.kind, self.kind)


APP = Actor("app", "app")
TABLE = {"company": "companies", "person": "people", "deal": "deals", "item": "items", "task": "tasks",
         "signal": "signals", "draft": "drafts", "stage": "stages"}
FIELDS = {
    "company": {"name", "domain", "status", "relationship", "summary", "industry", "size", "location", "fit_score",
                "fit_reasons"},
    "person": {"name", "title", "phone", "url", "role", "company_id", "left_company"},
    "deal": {"name", "stage", "status", "amount", "expected_close", "next_step", "health", "waiting_on_us", "why",
             "summary", "source", "company_id", "person_id"},
}
STAGE_FAMILY = {"stage", "status", "closed_at"}      # one fact: they move together and share the stage lock
CHOICES = {("company", "status"): {"lead", "open", "customer", "other"},
           ("company", "relationship"): {"prospect", "customer", "partner", "vendor", "other"},
           ("deal", "health"): {"good", "watch", "at risk", "stalled"},
           ("deal", "source"): {"inbound", "outbound", "import", "manual"},
           ("person", "role"): {"champion", "decision maker", "blocker", "user", "influencer", "other"}}


def _j(v):
    return json.loads(json.dumps(v, default=str))


def norm(s: str | None) -> str:
    s = (s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_in(quote: str | None, text: str | None) -> bool:
    qn = norm(quote)
    return len(qn) >= 3 and qn in norm(text)


def item_text(item: dict) -> str:
    return f"{item.get('subject') or ''}\n{item.get('body') or ''}"


def domain_of(email: str | None) -> str:
    return (email or "").rsplit("@", 1)[-1].strip().lower() if "@" in (email or "") else ""


def bare_domain(v: str | None) -> str | None:
    """'https://www.Acme.com/about' -> 'acme.com'."""
    s = (v or "").strip().lower()
    if not s:
        return None
    s = re.sub(r"^[a-z]+://", "", s).split("/")[0].split("?")[0].split("#")[0].split("@")[-1].split(":")[0]
    s = s[4:] if s.startswith("www.") else s
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", s):
        raise Refused(f"{v!r} is not a domain like example.com.")
    return s


# ---- runs and the ledger ---------------------------------------------------------------------------------------
def start_run(job: str, actor: Actor, label: str | None = None, trigger: str | None = None) -> int:
    return val("INSERT INTO runs (job, label, trigger, actor) VALUES (%s, %s, %s, %s) RETURNING id",
               job, label or job, trigger or actor.kind, actor.label)


def step(run_id: int, text: str, data=None) -> None:
    q("INSERT INTO run_steps (run_id, text, data) VALUES (%s, %s, %s)", run_id, text,
      js(_j(data)) if data is not None else None)


def finish_run(run_id: int, summary: str, status: str = "done") -> None:
    q("UPDATE runs SET status = %s, summary = %s, ended_at = now() WHERE id = %s", status, summary, run_id)


def price(model: str, usage: dict) -> Decimal:
    p = config.prices().get(model)
    if not p:
        raise Refused(f"No price for model {model!r}. Add it to PRICES_JSON.")
    cents = sum(Decimal(str(usage.get(f"{k}_tokens") or 0)) * Decimal(str(p[k])) for k in
                ("input", "output")) + Decimal(str(usage.get("cache_read_input_tokens") or 0)) * Decimal(
        str(p["cache_read"])) + Decimal(str(usage.get("cache_creation_input_tokens") or 0)) * Decimal(
        str(p["cache_write"]))
    return (cents / Decimal(1_000_000)).quantize(Decimal("0.0001"))


def charge(what: str, cost, *, base: bool, run_id: int | None = None, ref: str | None = None,
           plan_item_id: int | None = None, model: str | None = None, usage: dict | None = None) -> bool:
    """One ledger entry; a retry with the same ref is not charged twice. Returns True when charged."""
    usage = usage or {}
    row = one("INSERT INTO ledger (run_id, plan_item_id, what, cost, ref, base, model, input_tokens, output_tokens) "
              "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (ref) DO NOTHING RETURNING id",
              run_id, plan_item_id, what, Decimal(str(cost)), ref, base, model, usage.get("input_tokens"),
              usage.get("output_tokens"))
    if not row:
        return False
    if run_id:
        q("UPDATE runs SET cost = cost + %s WHERE id = %s", Decimal(str(cost)), run_id)
    if plan_item_id:
        q("UPDATE plan_items SET actual_cost = actual_cost + %s WHERE id = %s", Decimal(str(cost)), plan_item_id)
    return True


def charge_usage(what: str, usage: dict | None, *, base: bool, run_id=None, ref=None, plan_item_id=None) -> Decimal:
    """Price an agent's reported token usage ({model, input_tokens, output_tokens, ...}) and charge it."""
    if not usage:
        return Decimal(0)
    if not isinstance(usage, dict) or not usage.get("model"):
        raise Refused("usage needs model, input_tokens and output_tokens.")
    cost = price(str(usage["model"]), usage)
    charge(what, cost, base=base, run_id=run_id, ref=ref, plan_item_id=plan_item_id, model=usage["model"],
           usage=usage)
    return cost


def audit(actor: Actor, action: str, entity: str | None = None, entity_id: int | None = None, detail=None) -> None:
    q("INSERT INTO audit (actor, action, entity, entity_id, detail) VALUES (%s, %s, %s, %s, %s)",
      actor.label, action, entity, entity_id, js(_j(detail or {})))


# ---- privacy ---------------------------------------------------------------------------------------------------
def private_email(email: str | None) -> bool:
    e, d = (email or "").strip().lower(), domain_of(email)
    if not e:
        return False
    return bool(val("SELECT 1 FROM privacy_rules WHERE (kind = 'email' AND value = %s) OR (kind = 'domain' AND "
                    "(%s = value OR %s LIKE '%%.' || value))", e, d, d))


def private_domain(domain: str | None) -> bool:
    d = (domain or "").lower()
    return bool(d) and bool(val("SELECT 1 FROM privacy_rules WHERE kind = 'domain' AND (%s = value OR %s LIKE "
                                "'%%.' || value)", d, d))


def _people_for_rule(kind: str, value: str) -> list[int]:
    if kind == "email":
        return [r["id"] for r in q("SELECT id FROM people WHERE lower(email) = %s OR %s = ANY(alt_emails)", value,
                                   value)]
    return [r["id"] for r in q("SELECT id FROM people WHERE split_part(lower(email), '@', 2) = %s OR "
                               "split_part(lower(email), '@', 2) LIKE '%%.' || %s", value, value)]


def add_privacy_rule(kind: str, value: str, actor: Actor) -> dict:
    if actor.kind != "person":
        raise Forbidden("Only a signed-in person can change the privacy list.")
    if kind not in ("email", "domain"):
        raise Refused("kind is email or domain.")
    value = value.strip().lower() if kind == "email" else bare_domain(value)
    if kind == "email" and "@" not in value:
        raise Refused(f"{value!r} is not an email address.")
    with tx():
        q("INSERT INTO privacy_rules (kind, value) VALUES (%s, %s) ON CONFLICT DO NOTHING", kind, value)
        pids = _people_for_rule(kind, value)
        cids = [r["id"] for r in q("SELECT id FROM companies WHERE lower(domain) = %s OR lower(domain) LIKE "
                                   "'%%.' || %s", value, value)] if kind == "domain" else []
        emails = [r["email"] for r in q("SELECT email FROM people WHERE id = ANY(%s)", pids)]
        for col, ids in (("person_id", pids), ("company_id", cids)):
            if not ids:
                continue
            for t in ("items", "signals", "tasks", "drafts"):
                q(f"DELETE FROM {t} WHERE {col} = ANY(%s)", ids)
            q("DELETE FROM plan_items WHERE entity = %s AND entity_id = ANY(%s)",
              "person" if col == "person_id" else "company", ids)
        for e in emails:
            q("UPDATE items SET participants = array_remove(participants, %s) WHERE %s = ANY(participants)", e, e)
        if pids:
            q("UPDATE people SET name = NULL, title = NULL, phone = NULL, url = NULL, role = NULL, private = true "
              "WHERE id = ANY(%s)", pids)
            q("UPDATE changes SET old = NULL, new = NULL, quote = NULL WHERE entity = 'person' AND entity_id = ANY(%s)",
              pids)
        if cids:
            q("UPDATE companies SET summary = NULL, private = true WHERE id = ANY(%s)", cids)
            q("UPDATE changes SET old = NULL, new = NULL, quote = NULL WHERE entity = 'company' AND "
              "entity_id = ANY(%s)", cids)
            dids = [r["id"] for r in q("SELECT id FROM deals WHERE company_id = ANY(%s)", cids)]
            q("UPDATE deals SET summary = NULL, why = NULL, next_step = NULL WHERE id = ANY(%s)", dids)
            q("UPDATE changes SET old = NULL, new = NULL, quote = NULL WHERE entity = 'deal' AND entity_id = ANY(%s)",
              dids)
        audit(actor, "privacy.add", detail={"kind": kind})
    return {"added": {"kind": kind, "value": value}, "purged_people": len(pids), "purged_companies": len(cids)}


def remove_privacy_rule(rule_id: int, actor: Actor) -> dict:
    if actor.kind != "person":
        raise Forbidden("Only a signed-in person can change the privacy list.")
    with tx():
        r = one("DELETE FROM privacy_rules WHERE id = %s RETURNING kind, value", int(rule_id))
        if not r:
            raise NotFound("No such rule.")
        for p in q("SELECT id, email FROM people WHERE private"):
            if not private_email(p["email"]):
                q("UPDATE people SET private = false WHERE id = %s", p["id"])
        for c in q("SELECT id, domain FROM companies WHERE private"):
            if not private_domain(c["domain"]):
                q("UPDATE companies SET private = false WHERE id = %s", c["id"])
        audit(actor, "privacy.remove", detail={"kind": r["kind"]})
    return {"removed": r}


# ---- reading ---------------------------------------------------------------------------------------------------
def get(entity: str, rid, *, for_write: bool = False) -> dict:
    if entity not in FIELDS:
        raise Refused(f"entity is one of {sorted(FIELDS)}.")
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        raise NotFound(f"No {entity} {rid!r}.") from None
    row = one(f"SELECT * FROM {TABLE[entity]} WHERE id = %s AND merged_into IS NULL", rid)
    if row and _hidden(entity, row):
        if for_write:
            raise Forbidden(f"This {entity} is on the privacy list; it cannot be changed.")
        row = None
    if not row:
        raise NotFound(f"No {entity} {rid}.")
    return row


def _hidden(entity: str, row: dict) -> bool:
    if row.get("private"):
        return True
    if entity == "deal" and row.get("company_id"):
        return bool(val("SELECT private FROM companies WHERE id = %s", row["company_id"]))
    return False


def locks_of(entity: str, rid: int) -> dict[str, dict]:
    return {r["field"]: r for r in q("SELECT field, who, at FROM locks WHERE entity = %s AND entity_id = %s",
                                     entity, rid)}


def proof_of(entity: str, rid: int) -> dict[str, dict]:
    """Latest live change per field: the proof dot."""
    rows = q("SELECT DISTINCT ON (field) field, new, actor, actor_kind, item_id, quote, source, confidence, run_id, at "
             "FROM changes WHERE entity = %s AND entity_id = %s AND NOT undone ORDER BY field, id DESC", entity, rid)
    return {r["field"]: r for r in rows}


# ---- writing ---------------------------------------------------------------------------------------------------
def _clean(entity: str, field: str, value):
    if value is None or value == "":
        return None
    if field in ("amount",):
        try:
            d = Decimal(str(value).replace(",", "").replace("$", "").strip())
        except InvalidOperation:
            raise Refused(f"amount {value!r} is not a number.") from None
        if d < 0:
            raise Refused("amount cannot be negative.")
        return d
    if field == "expected_close":
        try:
            return date.fromisoformat(str(value)[:10])          # a date, never shifted by time zone
        except ValueError:
            raise Refused(f"expected_close {value!r} is not a date like 2026-12-31.") from None
    if field in ("waiting_on_us", "left_company"):
        return value if isinstance(value, bool) else str(value).lower() in ("true", "yes", "1")
    if field == "fit_score":
        n = int(value)
        if not 0 <= n <= 100:
            raise Refused("fit_score is 0 to 100.")
        return n
    if field in ("company_id", "person_id"):
        return int(value)
    if field == "domain":
        return bare_domain(value)
    v = str(value).strip()
    allowed = CHOICES.get((entity, field))
    if allowed and v.lower() not in allowed:
        raise Refused(f"{field} is one of {sorted(allowed)}, not {v!r}.")
    return v.lower() if allowed else v[:4000]


def _stage_updates(row: dict, field: str, value) -> dict:
    """stage, status and closed time as one fact. An unknown stage is refused, never mapped."""
    if field == "stage":
        st = one("SELECT name, kind FROM stages WHERE lower(name) = lower(%s)", str(value or ""))
        if not st:
            names = [r["name"] for r in q("SELECT name FROM stages ORDER BY position")]
            raise Refused(f"Unknown stage {value!r}. Stages: {', '.join(names)}.")
    else:
        s = str(value or "").lower()
        if s not in ("open", "won", "lost"):
            raise Refused("status is open, won or lost.")
        cur = one("SELECT name, kind FROM stages WHERE name = %s", row["stage"])
        st = cur if cur and cur["kind"] == s else one(
            "SELECT name, kind FROM stages WHERE kind = %s ORDER BY position LIMIT 1", s)
    closed = row.get("closed_at") if st["kind"] != "open" else None
    if st["kind"] != "open" and not closed:
        closed = config.now()
    return {"stage": st["name"], "status": st["kind"], "closed_at": closed}


def write_raw(entity: str, rid: int, field: str, old, new, actor: Actor, *, run_id=None, item_id=None, quote=None,
              source=None, confidence=None) -> None:
    q(f"UPDATE {TABLE[entity]} SET {field} = %s WHERE id = %s", new, rid)
    q("INSERT INTO changes (entity, entity_id, field, old, new, actor, actor_kind, item_id, quote, source, confidence, "
      "run_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", entity, rid, field, js(_j(old)), js(_j(new)),
      actor.label, actor.kind, item_id, quote, source, confidence, run_id)


def set_field(entity: str, rid, field: str, value, actor: Actor, *, run_id=None, item_id=None, quote=None,
              source=None, confidence=None, lock: bool | None = None) -> dict:
    """Write one value with its proof. Refuses: unknown field, no proof, a locked field (unless a person), private."""
    if field not in FIELDS.get(entity, ()):
        raise Refused(f"{entity} has no writable field {field!r}.")
    row = get(entity, rid, for_write=True)
    rid = row["id"]
    if actor.kind == "person":
        source = source or f"typed by {actor.name}"
        lock = True if lock is None else lock
    elif item_id is not None:
        item = one("SELECT * FROM items WHERE id = %s", int(item_id))
        if not item or not quote_in(quote, item_text(item)):
            raise Refused(f"the quote is not in item {item_id}.")
    elif not (source and str(source).strip()):
        raise Refused("proof needed: an item number with an exact quote, or a source sentence.")
    lock_key = "stage" if field in STAGE_FAMILY else field
    if actor.kind != "person" and one("SELECT 1 AS x FROM locks WHERE entity = %s AND entity_id = %s AND field = %s",
                                      entity, rid, lock_key):
        raise Refused(f"{entity} {rid} {lock_key} is locked by a person.")
    new = _clean(entity, field, value)
    updates = _stage_updates(row, field, new) if entity == "deal" and field in ("stage", "status") else {field: new}
    changed = {}
    with tx():
        for f, v in updates.items():
            if _j(row.get(f)) != _j(v):
                write_raw(entity, rid, f, row.get(f), v, actor, run_id=run_id, item_id=item_id, quote=quote,
                          source=source, confidence=confidence)
                changed[f] = v
        if lock:
            q("INSERT INTO locks (entity, entity_id, field, who, run_id) VALUES (%s, %s, %s, %s, %s) "
              "ON CONFLICT DO NOTHING", entity, rid, lock_key, actor.label, run_id if actor.kind != "person" else None)
        if actor.kind == "agent":
            audit(actor, "set_field", entity, rid, {"field": field})
    return {"entity": entity, "id": rid, "field": field, "changed": _j(changed)}


def lock_field(entity: str, rid, field: str, actor: Actor) -> dict:
    row = get(entity, rid, for_write=True)
    key = "stage" if field in STAGE_FAMILY else field
    q("INSERT INTO locks (entity, entity_id, field, who) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
      entity, row["id"], key, actor.label)
    return {"locked": key}


def unlock_field(entity: str, rid, field: str, actor: Actor) -> dict:
    if actor.kind != "person":
        raise Forbidden("Agents cannot remove a lock; ask the owner.")
    row = get(entity, rid, for_write=True)
    key = "stage" if field in STAGE_FAMILY else field
    q("DELETE FROM locks WHERE entity = %s AND entity_id = %s AND field = %s", entity, row["id"], key)
    return {"unlocked": key}


# ---- creating --------------------------------------------------------------------------------------------------
def ensure_company(domain: str | None, name: str | None = None, *, run_id=None, sample=False) -> int | None:
    from . import config as c
    if not domain or domain in c.FREE_MAIL:
        return None
    row = one("SELECT id FROM companies WHERE lower(domain) = %s AND merged_into IS NULL", domain.lower())
    if row:
        return row["id"]
    guess = name or domain.split(".")[0].replace("-", " ").title()
    return val("INSERT INTO companies (name, domain, sample, created_run) VALUES (%s, %s, %s, %s) "
               "ON CONFLICT DO NOTHING RETURNING id", guess, domain.lower(), sample, run_id) or val(
        "SELECT id FROM companies WHERE lower(domain) = %s AND merged_into IS NULL", domain.lower())


def ensure_person(email: str, name: str | None = None, *, run_id=None, sample=False) -> dict:
    email = email.strip().lower()
    row = one("SELECT * FROM people WHERE (lower(email) = %s OR %s = ANY(alt_emails)) AND merged_into IS NULL", email,
              email)
    if row:
        return row
    cid = ensure_company(domain_of(email), run_id=run_id, sample=sample)
    if cid is None:      # free-mail address: an account of one person
        cid = val("INSERT INTO companies (name, ext_id, sample, created_run) VALUES (%s, %s, %s, %s) RETURNING id",
                  (name or "").strip() or email, f"person:{email}", sample, run_id)
    pid = val("INSERT INTO people (email, name, company_id, private, sample, created_run) VALUES (%s, %s, %s, %s, %s, "
              "%s) ON CONFLICT DO NOTHING RETURNING id", email, (name or "").strip() or None, cid,
              private_email(email), sample, run_id)
    return one("SELECT * FROM people WHERE id = %s", pid) if pid else one(
        "SELECT * FROM people WHERE lower(email) = %s AND merged_into IS NULL", email)


# ---- undo ------------------------------------------------------------------------------------------------------
CREATED = ("drafts", "tasks", "signals", "questions", "playbooks", "items", "deals", "people", "companies")


def undo_run(run_id, actor: Actor) -> dict:
    with tx():
        run = one("SELECT * FROM runs WHERE id = %s FOR UPDATE", int(run_id))
        if not run:
            raise NotFound(f"No run {run_id}.")
        if run["undone_at"]:
            raise Refused(f"Run {run_id} was already undone.")
        if run["job"] in ("observe", "backfill"):
            raise Refused("Mail and calendar capture is not undone: captured mail stays.")
        chs = q("SELECT * FROM changes WHERE run_id = %s AND NOT undone ORDER BY id DESC", run["id"])
        for ch in chs:
            t = TABLE[ch["entity"]]
            if t in CREATED and val(f"SELECT created_run FROM {t} WHERE id = %s", ch["entity_id"]) == run["id"]:
                continue        # the row itself goes below; no need to rewind its fields
            q(f"UPDATE {t} SET {ch['field']} = %s WHERE id = %s", ch["old"], ch["entity_id"])
        q("UPDATE changes SET undone = true WHERE run_id = %s", run["id"])
        q("DELETE FROM locks WHERE run_id = %s", run["id"])
        removed = {}
        for t in CREATED:
            n = len(q(f"DELETE FROM {t} WHERE created_run = %s RETURNING 1 AS x", run["id"]))
            if n:
                removed[t] = n
        q("UPDATE plan_items SET status = 'planned', result = NULL, run_id = NULL WHERE run_id = %s AND "
          "status <> 'done'", run["id"])
        q("UPDATE runs SET undone_at = now() WHERE id = %s", run["id"])
        audit(actor, "undo", "run", run["id"], {"fields": len(chs), "removed": removed})
    return {"undone": run["id"], "fields_restored": len(chs), "removed": removed,
            "note": "Drafts already saved in the mailbox stay there; delete them in Gmail if needed."}


# ---- merge -----------------------------------------------------------------------------------------------------
LINKS = {"company": [("items", "item", "company_id"), ("deals", "deal", "company_id"), ("tasks", "task", "company_id"),
                     ("signals", "signal", "company_id"), ("drafts", "draft", "company_id"),
                     ("people", "person", "company_id")],
         "person": [("items", "item", "person_id"), ("deals", "deal", "person_id"), ("tasks", "task", "person_id"),
                    ("signals", "signal", "person_id"), ("drafts", "draft", "person_id")]}


def merge(entity: str, keep_id, other_id, actor: Actor) -> dict:
    if entity not in LINKS:
        raise Refused("Merge works on company or person.")
    keep, other = get(entity, keep_id, for_write=True), get(entity, other_id, for_write=True)
    if keep["id"] == other["id"]:
        raise Refused("Pick two different records.")
    with tx():
        run = start_run("merge", actor, f"merge {entity} {other['id']} into {keep['id']}")
        proofs, locks = proof_of(entity, other["id"]), locks_of(entity, other["id"])
        keep_locks = locks_of(entity, keep["id"])
        copied = []
        for f in sorted(FIELDS[entity] - {"company_id", "person_id"}):
            if keep.get(f) in (None, "") and other.get(f) not in (None, "") and f not in keep_locks:
                p = proofs.get(f) or {}
                write_raw(entity, keep["id"], f, keep.get(f), other[f], actor, run_id=run, item_id=p.get("item_id"),
                          quote=p.get("quote"), source=p.get("source") or f"merged from {entity} {other['id']}")
                copied.append(f)
                if f in locks:
                    q("INSERT INTO locks (entity, entity_id, field, who, run_id) VALUES (%s, %s, %s, %s, %s) "
                      "ON CONFLICT DO NOTHING", entity, keep["id"], f, locks[f]["who"], run)
        moved = 0
        for table, ent, col in LINKS[entity]:
            for r in q(f"SELECT id FROM {table} WHERE {col} = %s", other["id"]):
                write_raw(ent, r["id"], col, other["id"], keep["id"], actor, run_id=run, source="merge")
                moved += 1
        if entity == "person" and other.get("email"):
            write_raw("person", keep["id"], "alt_emails", keep["alt_emails"],
                      sorted(set(keep["alt_emails"]) | {other["email"]} | set(other["alt_emails"])), actor,
                      run_id=run, source="merge")
        write_raw(entity, other["id"], "merged_into", None, keep["id"], actor, run_id=run, source="merge")
        finish_run(run, f"Merged {entity} {other['id']} into {keep['id']}: {len(copied)} values copied, "
                        f"{moved} links moved.")
        audit(actor, "merge", entity, keep["id"], {"other": other["id"]})
    return {"run": run, "kept": keep["id"], "merged": other["id"], "copied": copied, "links_moved": moved}
