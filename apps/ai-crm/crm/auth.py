"""Owner login (magic link via Resend, else a one-time admin token), server-side sessions, CSRF, login rate limit,
and agent tokens (crm_..., hashed, scoped read or read+write). Secrets are stored only as hashes and compared in
constant time."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import timedelta

import httpx

from . import config
from .db import one, q, val
from .records import Actor, Forbidden, NotFound, Refused, audit

SESSION_DAYS = 30
LINK_MINUTES = 15
FAILS_MAX, FAILS_WINDOW = 5, 15 * 60
# shortcut: per-process memory; several app instances each count separately. Move to Postgres when scaling out.
_fails: dict[str, list[float]] = {}


def h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def limited(ip: str) -> bool:
    now = time.monotonic()
    _fails[ip] = [t for t in _fails.get(ip, []) if now - t < FAILS_WINDOW]
    return len(_fails[ip]) >= FAILS_MAX


def failed(ip: str) -> None:
    _fails.setdefault(ip, []).append(time.monotonic())


# ---- admin token mode ------------------------------------------------------------------------------------------
def ensure_admin_token(printer=print) -> str | None:
    """On first start (no magic-link mode, no token yet): make one, print it once, store only its hash."""
    if config.magic_mode() or val("SELECT admin_token_hash FROM settings WHERE id = 1"):
        return None
    return rotate_admin_token(printer)


def rotate_admin_token(printer=print) -> str:
    tok = "adm_" + secrets.token_urlsafe(24)
    q("UPDATE settings SET admin_token_hash = %s WHERE id = 1", h(tok))
    printer(f"AI CRM admin token (shown once, store it safely): {tok}")
    return tok


def login_token(token: str, ip: str) -> str:
    if limited(ip):
        raise Refused("Too many attempts. Wait 15 minutes.")
    stored = val("SELECT admin_token_hash FROM settings WHERE id = 1") or ""
    if not stored or not same(h(token or ""), stored):
        failed(ip)
        raise Refused("That token is not right.")
    return new_session("admin")


# ---- magic link mode -------------------------------------------------------------------------------------------
_sender = None


def send_mail(to: str, subject: str, text: str) -> None:
    if _sender:
        return _sender(to, subject, text)
    httpx.post("https://api.resend.com/emails", timeout=15, headers={
        "Authorization": f"Bearer {config.env('RESEND_API_KEY')}"}, json={
        "from": config.env("MAIL_FROM", "AI CRM <onboarding@resend.dev>"), "to": [to], "subject": subject,
        "text": text})


def set_sender(f) -> None:
    global _sender
    _sender = f


def request_link(email: str, base_url: str, ip: str) -> None:
    """Same answer whether or not the email is allowed."""
    if limited(ip):
        raise Refused("Too many attempts. Wait 15 minutes.")
    e = (email or "").strip().lower()
    if e not in config.owner_emails():
        failed(ip)
        return
    tok = secrets.token_urlsafe(32)
    q("INSERT INTO magic_links (hash, email, expires_at) VALUES (%s, %s, %s)", h(tok), e,
      config.now() + timedelta(minutes=LINK_MINUTES))
    send_mail(e, "Your AI CRM sign-in link", f"Sign in (valid {LINK_MINUTES} minutes, works once):\n"
                                             f"{base_url.rstrip('/')}/login/magic?t={tok}")


def use_link(tok: str) -> str:
    row = one("UPDATE magic_links SET used_at = now() WHERE hash = %s AND used_at IS NULL AND expires_at > %s "
              "RETURNING email", h(tok or ""), config.now())
    if not row:
        raise Refused("This link is invalid, used or expired. Ask for a new one.")
    return new_session(row["email"])


# ---- sessions --------------------------------------------------------------------------------------------------
def new_session(email: str) -> str:
    mid = val("SELECT id FROM members WHERE email = %s", email) or val(
        "INSERT INTO members (email, role) VALUES (%s, CASE WHEN EXISTS (SELECT 1 FROM members) THEN 'member' ELSE "
        "'admin' END) RETURNING id", email)
    sid = secrets.token_urlsafe(32)
    q("INSERT INTO sessions (id_hash, member_id, expires_at) VALUES (%s, %s, %s)", h(sid), mid,
      config.now() + timedelta(days=SESSION_DAYS))
    return sid


def session_member(sid: str | None) -> dict | None:
    if not sid:
        return None
    return one("SELECT m.* FROM sessions s JOIN members m ON m.id = s.member_id WHERE s.id_hash = %s AND "
               "s.expires_at > %s", h(sid), config.now())


def logout(sid: str | None) -> None:
    if sid:
        q("DELETE FROM sessions WHERE id_hash = %s", h(sid))


# ---- agent tokens ----------------------------------------------------------------------------------------------
def create_token(name: str, scope: str, actor: Actor) -> dict:
    if actor.kind != "person":
        raise Forbidden("Only a signed-in person can create tokens.")
    if scope not in ("read", "write"):
        raise Refused("scope is read or write (read+write).")
    name = (name or "").strip()[:60]
    if not name:
        raise Refused("Give the token a name, e.g. crm-clerk.")
    tok = "crm_" + secrets.token_urlsafe(30)
    q("INSERT INTO agent_tokens (name, hash, prefix, scope) VALUES (%s, %s, %s, %s)", name, h(tok), tok[:10], scope)
    audit(actor, "token.create", detail={"name": name, "scope": scope})
    return {"name": name, "scope": scope, "token": tok, "note": "Shown once. Paste it into the CRM MCP entry."}


def revoke_token(name: str, actor: Actor) -> dict:
    if actor.kind != "person":
        raise Forbidden("Only a signed-in person can revoke tokens.")
    r = one("UPDATE agent_tokens SET revoked_at = now() WHERE name = %s AND revoked_at IS NULL RETURNING name", name)
    if not r:
        raise NotFound("No active token with that name.")
    audit(actor, "token.revoke", detail={"name": name})
    return {"revoked": name}


def list_tokens() -> list[dict]:
    return q("SELECT name, prefix, scope, last_used, revoked_at, created_at FROM agent_tokens ORDER BY id")


def token_actor(header: str | None) -> Actor | None:
    tok = (header or "").removeprefix("Bearer ").strip()
    if not tok.startswith("crm_"):
        return None
    row = one("UPDATE agent_tokens SET last_used = now() WHERE hash = %s AND revoked_at IS NULL RETURNING name, scope",
              h(tok))
    return Actor("agent", row["name"], row["scope"]) if row else None
