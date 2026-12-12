"""Offline test harness: a real Postgres (TEST_DATABASE_URL, default a local crm_test database), a fake PixelStaff MCP
(httpx.MockTransport), a fake Messages API, and the Starlette test client. No network, no keys."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest

os.environ["CRM_TEST"] = "1"
os.environ["CRM_NO_WORKER"] = "1"

from crm import auth, config, db, mailcal, model  # noqa: E402
from crm.records import Actor  # noqa: E402

DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://localhost/crm_test")
OWNER = Actor("person", "owner@seller.test")
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)      # a Wednesday, 10:00 in New York


def _ensure_db():
    base, name = DSN.rsplit("/", 1)
    try:
        psycopg.connect(DSN).close()
    except psycopg.OperationalError:
        with psycopg.connect(base + "/postgres", autocommit=True) as c:
            c.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture(scope="session", autouse=True)
def database():
    _ensure_db()
    db.connect(DSN)
    yield
    db.close()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    tables = [r["tablename"] for r in db.q("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    db.q("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
    for m in sorted(db.MIGRATIONS.glob("*.sql")):
        db.q(m.read_text())
    for k in ("ANTHROPIC_API_KEY", "RESEND_API_KEY", "OWNER_EMAIL", "PIXELSTAFF_API_KEY", "PUBLIC_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APP_TIMEZONE", "America/New_York")
    config.set_now(NOW)
    auth._fails.clear()
    yield
    config.set_now(None)
    auth.set_sender(None)
    mailcal.set_factory(None)
    model.set_factory(None)


# ---- fake PixelStaff MCP -----------------------------------------------------------------------------------------
class FakeMCP:
    def __init__(self):
        self.accounts = {"gmail": [], "google-calendar": []}
        self.messages: list[dict] = []
        self.events: list[dict] = []
        self.calls: list[dict] = []
        self.drafts: list[dict] = []
        self.page = 50

    def handle(self, req: httpx.Request) -> httpx.Response:
        slug = req.url.path.strip("/").split("/")[0]
        body = json.loads(req.content)
        tool, args = body["params"]["name"], body["params"].get("arguments") or {}
        self.calls.append({"slug": slug, "tool": tool, "args": args, "auth": req.headers.get("authorization")})
        data = getattr(self, "t_" + tool)(args, slug)
        if tool == "get_thread":   # some tools answer as text content, like FastMCP does
            result = {"content": [{"type": "text", "text": json.dumps(data)}]}
        else:
            result = {"structuredContent": data, "content": [{"type": "text", "text": json.dumps(data)}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def t_list_connections(self, a, slug):
        return {"connections": self.accounts[slug]}

    def t_connect_gmail(self, a, slug):
        return {"url": "https://connect.test/gmail", "expires_in_minutes": 30}

    def t_connect_google_calendar(self, a, slug):
        return {"url": "https://connect.test/calendar", "expires_in_minutes": 30}

    def t_search_messages(self, a, slug):
        start = int(a.get("cursor") or 0)
        n = min(int(a.get("limit") or 50), self.page)
        chunk = self.messages[start:start + n]
        nxt = str(start + n) if start + n < len(self.messages) else None
        return {"messages": [{k: v for k, v in m.items() if k != "body"} for m in chunk], "next_cursor": nxt}

    def t_get_thread(self, a, slug):
        return {"messages": [m for m in self.messages if m["thread_id"] == a["thread_id"]]}

    def t_list_events(self, a, slug):
        lo, hi = datetime.fromisoformat(a["time_min"]), datetime.fromisoformat(a["time_max"])
        return {"events": [e for e in self.events if lo <= datetime.fromisoformat(e["start"]) < hi],
                "next_cursor": None}

    def t_create_draft(self, a, slug):
        if a.get("preview", True):
            return {"preview": True, "applied": 0, "preview_token": "pt-1"}
        assert a.get("preview_token") == "pt-1"
        self.drafts.append(a)
        return {"applied": 1, "draft_id": f"draft-{len(self.drafts)}"}

    def tools(self):
        return [c["tool"] for c in self.calls]


@pytest.fixture
def mcp():
    fake = FakeMCP()
    mailcal.set_factory(lambda account=None: mailcal.PixelStaffMCP(
        key="psk_test", base="https://mcp.test", transport=httpx.MockTransport(fake.handle), account=account))
    return fake


# ---- fake Messages API -------------------------------------------------------------------------------------------
class FakeModel:
    def __init__(self):
        self.replies: list = []
        self.requests: list[dict] = []

    def handle(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.requests.append({"body": body, "headers": dict(req.headers)})
        r = self.replies.pop(0) if self.replies else {"facts": []}
        if callable(r):
            r = r(body)
        if isinstance(r, httpx.Response):
            return r
        stop = "end_turn"
        if isinstance(r, tuple):
            r, stop = r
        text = r if isinstance(r, str) else json.dumps(r)
        return httpx.Response(200, json={"content": [{"type": "text", "text": text}], "stop_reason": stop,
                                         "usage": {"input_tokens": 1000, "output_tokens": 200}})


@pytest.fixture
def llm(monkeypatch):
    fake = FakeModel()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    model.set_factory(lambda: model.Claude(key="test-key", transport=httpx.MockTransport(fake.handle)))
    return fake


# ---- web ---------------------------------------------------------------------------------------------------------
@pytest.fixture
def client():
    from starlette.testclient import TestClient
    from crm.web import app
    with TestClient(app) as c:
        yield c


def login(c) -> None:
    tok = auth.rotate_admin_token(printer=lambda s: None)
    r = c.post("/login", json={"token": tok})
    assert r.status_code == 200, r.text


def post(c, name, args=None):
    return c.post(f"/api/{name}", json=args or {}, headers={"x-csrf-token": c.cookies.get("crm_csrf")})


@pytest.fixture
def owner(client):
    login(client)
    return client


# ---- data helpers ------------------------------------------------------------------------------------------------
def mail(i, frm, to, subject, body, *, thread=None, at=None, cc=None, labels=None):
    return {"id": f"m{i}", "thread_id": thread or f"t{i}", "from": frm, "to": to, "cc": cc or "", "subject": subject,
            "date": (at or NOW - timedelta(hours=10 - i)).isoformat(), "snippet": body[:60],
            "labels": labels or ["INBOX"], "body": body}


def setup_company(domain="seller.test", name="Seller Co"):
    db.q("UPDATE settings SET company_name = %s, domain = %s, what_we_sell = 'Forecasting software' WHERE id = 1",
         name, domain)


def connect_mail(address="me@seller.test", kind="mail"):
    return db.val("INSERT INTO connections (kind, status, account, address) VALUES (%s, 'active', %s, %s) RETURNING id",
                  kind, address, address)
