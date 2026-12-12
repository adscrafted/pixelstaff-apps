"""Observe (no model): read connected mailboxes and calendars, keep only conversations with someone outside the
company, drop automated and private senders, store timeline items. Idempotent; large mailboxes finish over passes."""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from email.utils import getaddresses, parsedate_to_datetime

from . import config, mailcal
from .db import js, one, q, tx, val
from .records import (APP, Refused, charge, domain_of, ensure_person, finish_run, private_email, start_run, step)

MAX_PER_PASS = 200
EXCLUDE = "-category:promotions -category:social -category:updates -category:forums -in:chats"
AUTOMATED = re.compile(r"^(no-?reply|do-?not-?reply|donotreply|notifications?|notify|newsletters?|news|mailer|"
                       r"bounces?|marketing|digest|alerts?|automated|system|calendar-notification|billing)([+.-].*)?$")
BOUNCER = re.compile(r"^(mailer-daemon|postmaster)$")
LEFT = re.compile(r"(no longer (with|at|works?|employed)|has left (the company|\w+)|left the company|"
                  r"is no longer (with|at|part of))", re.I)
CATEGORY_LABELS = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS", "SPAM"}


# ---- who is inside ---------------------------------------------------------------------------------------------
def insiders() -> tuple[str | None, set[str]]:
    d = val("SELECT domain FROM settings WHERE id = 1")
    mailboxes = {r["address"].lower() for r in q("SELECT address FROM connections WHERE address IS NOT NULL")}
    return (d if d and d not in config.FREE_MAIL else None), mailboxes


def is_internal(addr: str, ours: tuple[str | None, set[str]]) -> bool:
    d, boxes = ours
    a = addr.lower()
    return a in boxes or (d is not None and domain_of(a) == d)


def automated(addr: str) -> bool:
    return bool(AUTOMATED.match(addr.split("@")[0].lower()))


def addrs(*headers) -> list[tuple[str, str]]:
    return [(n, a.lower()) for n, a in getaddresses([h for h in headers if h]) if "@" in a]


def clean_body(text: str | None) -> str:
    """Drop quoted history and signatures."""
    out = []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if s.startswith(">"):
            continue
        if (re.match(r"^On .{4,200}wrote:$", s) or s in ("--", "-- ") or re.match(r"^-{2,} ?Original Message", s, re.I)
                or re.match(r"^Sent from my ", s) or (out and re.match(r"^From: .+@", s))):
            break
        out.append(line.rstrip())
    return "\n".join(out).strip()[:20000]


def _when(v) -> datetime:
    if not v:
        return config.now()
    try:
        t = parsedate_to_datetime(v)
    except (TypeError, ValueError):
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=config.tz())


# ---- mail ------------------------------------------------------------------------------------------------------
def _left_signal(m: dict, run_id: int) -> None:
    body = m.get("body") or m.get("snippet") or ""
    hit = LEFT.search(body)
    if not hit:
        return
    for _, a in addrs(", ".join(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", body))):
        p = one("SELECT id, company_id FROM people WHERE lower(email) = %s AND NOT private", a)
        if p:
            q("UPDATE people SET left_company = true WHERE id = %s", p["id"])
            q("INSERT INTO signals (type, text, source, person_id, company_id, quote, dedupe) VALUES "
              "('left', %s, 'mail bounce', %s, %s, %s, %s) ON CONFLICT (dedupe) DO NOTHING",
              f"{a} may have left", p["id"], p["company_id"], hit.group(0), f"left:{a}")
            step(run_id, f"{a} may have left (bounce)")


def store_message(m: dict, conn: dict, ours, run_id: int) -> str:
    """Returns why it was kept or dropped (for counts in tests and the run log)."""
    sender = addrs(m.get("from"))
    if not sender:
        return "no sender"
    s_name, s_addr = sender[0]
    local = s_addr.split("@")[0]
    if BOUNCER.match(local) or re.match(r"^(automatic reply|auto:|out of office)", (m.get("subject") or "").lower()):
        _left_signal(m, run_id)
        return "bounce"
    if automated(s_addr) or CATEGORY_LABELS & set(m.get("labels") or []):
        return "automated"
    every = sender + addrs(m.get("to"), m.get("cc"))
    ext = [(n, a) for n, a in every if not is_internal(a, ours) and not automated(a)]
    if not ext:
        return "internal"
    if private_email(s_addr):
        return "private"
    ext = [(n, a) for n, a in ext if not private_email(a)]
    if not ext:
        return "private"
    inbound = not is_internal(s_addr, ours)
    people = {a: ensure_person(a, n) for n, a in ext}
    who = people[s_addr] if inbound else people[ext[0][1]]
    participants = sorted({a for _, a in every if not private_email(a)})
    at = _when(m.get("date"))
    iid = val("INSERT INTO items (kind, external_id, thread_id, connection_id, company_id, person_id, at, direction, "
              "subject, body, participants) VALUES ('email', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
              "ON CONFLICT (kind, external_id) DO NOTHING RETURNING id", m["id"], m.get("thread_id"), conn["id"],
              who["company_id"], who["id"], at, "in" if inbound else "out", (m.get("subject") or "")[:500],
              clean_body(m.get("body") or m.get("snippet")), participants)
    if iid:
        _touch(who, at)
        return "kept"
    return "seen"


def _touch(person: dict, at: datetime) -> None:
    q("UPDATE people SET last_activity = greatest(coalesce(last_activity, %s), %s) WHERE id = %s", at, at, person["id"])
    if person.get("company_id"):
        q("UPDATE companies SET last_activity = greatest(coalesce(last_activity, %s), %s) WHERE id = %s", at, at,
          person["company_id"])


def observe_mail(conn: dict, api, run_id: int, *, months: int | None = None) -> dict:
    cur = dict(conn["cursor"] or {})
    key = "backfill" if months else "backlog"
    now = config.now()
    if cur.get(key):
        query, page, end = cur[key]["query"], cur[key]["page"], cur[key]["end"]
    else:
        if months:
            end = datetime.fromisoformat(cur.get("first_from") or now.isoformat())
            start = end - timedelta(days=30 * months)
        else:
            start = datetime.fromisoformat(cur["synced_to"]) if cur.get("synced_to") else now - timedelta(days=14)
            end = now
            cur.setdefault("first_from", start.isoformat())
        query = f"after:{int(start.timestamp())} before:{int(end.timestamp()) + 1} {EXCLUDE}"
        page, end = None, end.isoformat()
    msgs = []
    while len(msgs) < MAX_PER_PASS:
        batch, page = api.list_messages(query, page, 50)
        msgs += batch
        if not page:
            break
    # whatever is left of the window is remembered and finished by later passes
    if page:
        cur[key] = {"query": query, "page": page, "end": end}
    else:
        cur.pop(key, None)
        if not months:
            cur["synced_to"] = end
    ours = insiders()
    counts: dict[str, int] = {}
    threads = []
    for m in msgs:
        every = addrs(m.get("from"), m.get("to"), m.get("cc"))
        if any(not is_internal(a, ours) for _, a in every) and m.get("thread_id") not in threads:
            threads.append(m.get("thread_id"))
        elif not any(not is_internal(a, ours) for _, a in every):
            counts["internal"] = counts.get("internal", 0) + 1
    wanted = {m["id"] for m in msgs}
    for t in threads:
        for full in api.get_thread(t):
            if full.get("id") not in wanted:
                continue
            with tx():
                why = store_message({**full, "thread_id": full.get("thread_id") or t}, conn, ours, run_id)
            counts[why] = counts.get(why, 0) + 1
    q("UPDATE connections SET cursor = %s, last_sync = now(), last_error = NULL WHERE id = %s", js(cur), conn["id"])
    step(run_id, f"mail {conn['address']}: read {len(msgs)}, {counts}", {"more": bool(page)})
    return {"read": len(msgs), "counts": counts, "more": bool(page)}


# ---- calendar --------------------------------------------------------------------------------------------------
def _ev_time(v) -> datetime:
    s = str(v)
    if len(s) == 10:
        return datetime.combine(datetime.fromisoformat(s).date(), time(0), config.tz())
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def remove_meeting(item_id: int) -> None:
    q("DELETE FROM items WHERE kind = 'prep' AND meta->>'meeting_item_id' = %s", str(item_id))
    q("DELETE FROM plan_items WHERE work_type = 'meeting_prep' AND entity = 'item' AND entity_id = %s", item_id)
    q("DELETE FROM items WHERE id = %s", item_id)


def observe_calendar(conn: dict, api, run_id: int) -> dict:
    now, cur = config.now(), dict(conn["cursor"] or {})
    lo = now - timedelta(days=1 if cur.get("synced") else 30)
    hi = now + timedelta(days=21)
    ours, seen, counts = insiders(), set(), {"kept": 0, "moved": 0, "removed": 0}
    for e in api.list_events(lo, hi):
        if e.get("status") == "cancelled" or not e.get("start"):
            continue
        ext = [a.lower() for a in e.get("attendees") or [] if a and not is_internal(a, ours) and not automated(a)]
        ext = [a for a in ext if not private_email(a)]
        if not ext:
            continue
        seen.add(e["id"])
        start, end = _ev_time(e["start"]), _ev_time(e.get("end") or e["start"])
        with tx():
            old = one("SELECT id, at, meta FROM items WHERE kind = 'meeting' AND external_id = %s", e["id"])
            if old:
                if old["at"] != start:
                    meta = {**old["meta"], "moves": int(old["meta"].get("moves", 0)) + 1, "end": end.isoformat()}
                    q("UPDATE items SET at = %s, meta = %s WHERE id = %s", start, js(meta), old["id"])
                    counts["moved"] += 1
                continue
            people = [ensure_person(a) for a in ext]
            q("INSERT INTO items (kind, external_id, connection_id, company_id, person_id, at, subject, body, "
              "participants, meta) VALUES ('meeting', %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
              e["id"], conn["id"], people[0]["company_id"], people[0]["id"], start, (e.get("summary") or "")[:500],
              clean_body(e.get("description")), sorted(set(ext)),
              js({"end": end.isoformat(), "url": e.get("url"), "location": e.get("location"), "moves": 0}))
            for p in people:
                _touch(p, min(start, now))
            counts["kept"] += 1
    # an upcoming meeting that was cancelled or disappeared goes, with its prep; past meetings stay
    for it in q("SELECT id, external_id FROM items WHERE kind = 'meeting' AND connection_id = %s AND at > %s AND "
                "at < %s", conn["id"], now, hi):
        if it["external_id"] not in seen:
            with tx():
                remove_meeting(it["id"])
            counts["removed"] += 1
    cur["synced"] = True
    q("UPDATE connections SET cursor = %s, last_sync = now(), last_error = NULL WHERE id = %s", js(cur), conn["id"])
    step(run_id, f"calendar {conn['address']}: {counts}")
    return counts


# ---- connections -----------------------------------------------------------------------------------------------
def connect(kind: str, member_id: int | None) -> dict:
    if kind not in ("mail", "calendar"):
        raise Refused("kind is mail or calendar.")
    link = mailcal.adapter().connect_link(kind)
    cid = val("INSERT INTO connections (member_id, kind, status) VALUES (%s, %s, 'pending') RETURNING id",
              member_id, kind)
    return {"connection": cid, "status": "pending", "link": link,
            "next_step": "Open the link and sign in with Google on PixelStaff's page (valid 30 minutes). The app "
                         "turns the connection active when the account appears."}


def refresh_pending() -> list[dict]:
    """Flip pending connections to active once the account shows in the connector's list."""
    out = []
    for c in q("SELECT * FROM connections WHERE status = 'pending' ORDER BY id"):
        taken = {r["account"] for r in q("SELECT account FROM connections WHERE kind = %s AND status = 'active'",
                                         c["kind"])}
        for a in mailcal.adapter().accounts(c["kind"]):
            if a.get("account") not in taken:
                q("UPDATE connections SET status = 'active', account = %s, address = %s WHERE id = %s",
                  a.get("account"), (a.get("name") or "").lower() or None, c["id"])
                out.append({"connection": c["id"], "address": a.get("name")})
                break
    return out


def observe_all(trigger: str = "schedule", months: int | None = None) -> dict:
    refresh_pending()
    run = start_run("backfill" if months else "observe", APP, "Read mail and calendar", trigger)
    calls, res = 0, {}
    for c in q("SELECT * FROM connections WHERE status = 'active' AND kind IN ('mail', 'calendar') ORDER BY id"):
        api = mailcal.adapter(c["account"])
        try:
            if c["kind"] == "mail":
                res[c["id"]] = observe_mail(c, api, run, months=months)
            elif not months:
                res[c["id"]] = observe_calendar(c, api, run)
        except mailcal.MCPError as e:
            q("UPDATE connections SET last_error = %s WHERE id = %s", str(e)[:500], c["id"])
            step(run, f"connection {c['id']} failed: {e}")
        calls += api.calls
    price = val("SELECT connector_call_cents FROM settings WHERE id = 1")
    if calls:
        charge(f"connector calls x{calls}", price * calls, base=True, run_id=run, ref=f"observe:{run}")
    finish_run(run, f"Read {len(res)} connections, {calls} connector calls.")
    return {"run": run, "connections": res, "calls": calls}
