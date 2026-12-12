"""Mail and calendar access behind one small interface, implemented over PixelStaff's hosted MCPs
(https://mcp.pixelstaff.ai/<slug>/mcp, stateless JSON-RPC over POST, `Authorization: Bearer psk_...`).

Safety rule 1: the app has no path that sends mail. `call()` refuses every tool not on ALLOWED, so a send tool
cannot be reached even if a caller (or an agent's text) names one. A direct Google OAuth adapter can be added later
by implementing the same five methods."""
from __future__ import annotations

import itertools
import json
from datetime import datetime, timedelta

import httpx

from . import config

# (connector slug, tool) pairs the app may call. Nothing that sends, deletes, labels or archives.
ALLOWED = {("gmail", "search_messages"), ("gmail", "get_thread"), ("gmail", "list_connections"),
           ("gmail", "connect_gmail"), ("gmail", "create_draft"),
           ("google-calendar", "list_events"), ("google-calendar", "list_connections"),
           ("google-calendar", "connect_google_calendar")}
WINDOW_DAYS = 60          # the calendar MCP allows at most 62 days per call
_ids = itertools.count(1)


class MCPError(Exception):
    pass


class PixelStaffMCP:
    def __init__(self, key: str | None = None, base: str | None = None, transport: httpx.BaseTransport | None = None,
                 account: str | None = None):
        self.key = key or config.env("PIXELSTAFF_API_KEY")
        self.base = (base or config.pixelstaff_base()).rstrip("/")
        self.account = account
        self.http = httpx.Client(transport=transport, timeout=60)
        self.calls = 0

    def call(self, slug: str, tool: str, args: dict | None = None) -> dict:
        if (slug, tool) not in ALLOWED:
            raise MCPError(f"Refused: {slug}:{tool} is not on the app's allow-list (read and draft only).")
        if not self.key:
            raise MCPError("PIXELSTAFF_API_KEY is not set.")
        args = {k: v for k, v in (args or {}).items() if v is not None}
        if self.account and tool not in ("list_connections",) and not tool.startswith("connect_"):
            args.setdefault("account", self.account)
        body = {"jsonrpc": "2.0", "id": next(_ids), "method": "tools/call", "params": {"name": tool, "arguments": args}}
        r = self.http.post(f"{self.base}/{slug}/mcp", json=body, headers={
            "Authorization": f"Bearer {self.key}", "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"})
        self.calls += 1
        if r.status_code == 401:
            raise MCPError("The PixelStaff API key was refused (401). Check PIXELSTAFF_API_KEY.")
        if r.status_code >= 400:
            raise MCPError(f"{slug}:{tool} answered HTTP {r.status_code}.")
        msg = r.json()
        if "error" in msg:
            raise MCPError(f"{slug}:{tool}: {msg['error'].get('message')}")
        res = msg.get("result") or {}
        data = res.get("structuredContent")
        if data is None:
            text = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
            try:
                data = json.loads(text) if text else {}
            except ValueError:
                data = {"text": text}
        if res.get("isError"):
            raise MCPError(f"{slug}:{tool}: {data.get('text') if isinstance(data, dict) else data}")
        if isinstance(data, dict) and set(data) == {"result"}:
            data = data["result"]
        return data

    # ---- the interface the core loop uses --------------------------------------------------------------------
    def connect_link(self, kind: str) -> str:
        slug = "gmail" if kind == "mail" else "google-calendar"
        return self.call(slug, f"connect_{slug.replace('-', '_')}")["url"]

    def accounts(self, kind: str) -> list[dict]:
        slug = "gmail" if kind == "mail" else "google-calendar"
        return self.call(slug, "list_connections").get("connections") or []

    def list_messages(self, query: str, cursor: str | None = None, limit: int = 50) -> tuple[list[dict], str | None]:
        res = self.call("gmail", "search_messages", {"query": query, "limit": min(limit, 50), "cursor": cursor})
        return res.get("messages") or [], res.get("next_cursor")

    def get_thread(self, thread_id: str) -> list[dict]:
        return self.call("gmail", "get_thread", {"thread_id": thread_id}).get("messages") or []

    def list_events(self, lo: datetime, hi: datetime) -> list[dict]:
        """Every event in [lo, hi), split into windows of at most 60 days and paged."""
        out, start = [], lo
        while start < hi:
            end = min(hi, start + timedelta(days=WINDOW_DAYS))
            cursor = None
            while True:
                res = self.call("google-calendar", "list_events", {"time_min": start.isoformat(),
                                                                   "time_max": end.isoformat(), "limit": 250,
                                                                   "cursor": cursor})
                out += res.get("events") or []
                cursor = res.get("next_cursor")
                if not cursor:
                    break
            start = end
        return out

    def create_draft(self, to: str, subject: str, body: str, reply_to_message_id: str | None = None) -> str | None:
        """Two-step write on our MCP: preview, then apply with the preview token. Creates a draft; never sends."""
        args = {"to": [to] if to else None, "subject": subject, "body": body,
                "reply_to_message_id": reply_to_message_id}
        pv = self.call("gmail", "create_draft", {**args, "preview": True})
        done = self.call("gmail", "create_draft", {**args, "preview": False, "preview_token": pv.get("preview_token")})
        return done.get("draft_id")


_factory = None


def adapter(account: str | None = None) -> PixelStaffMCP:
    """Tests swap the factory for a fake transport."""
    return _factory(account) if _factory else PixelStaffMCP(account=account)


def set_factory(f) -> None:
    global _factory
    _factory = f
