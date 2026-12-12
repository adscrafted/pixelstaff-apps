"""Environment, clock and the model price table. Everything here is read at call time so tests can change it."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
             "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com",
             "gmx.de", "mail.com", "zoho.com", "yandex.com", "fastmail.com", "hey.com", "qq.com", "163.com"}

# US cents per million tokens: input, output, cache read, cache write. Override with PRICES_JSON.
PRICES = {
    "claude-sonnet-5-5": {"input": 200, "output": 1000, "cache_read": 10, "cache_write": 250},
    "claude-haiku-5-5": {"input": 10, "output": 50, "cache_read": 1, "cache_write": 12.5},
    "claude-opus-5-5": {"input": 400, "output": 2000, "cache_read": 20, "cache_write": 500},
}


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def prices() -> dict:
    return {**PRICES, **json.loads(env("PRICES_JSON", "{}"))}


def model_smart() -> str:
    return env("CRM_MODEL", "claude-sonnet-5-5")


def model_cheap() -> str:
    return env("CRM_MODEL_CHEAP", "claude-haiku-5-5")


def tz() -> ZoneInfo:
    return ZoneInfo(env("APP_TIMEZONE", "America/New_York"))


_fixed_now: datetime | None = None


def now() -> datetime:
    return _fixed_now or datetime.now(timezone.utc)


def set_now(t: datetime | None) -> None:
    """Tests freeze the clock with this."""
    global _fixed_now
    _fixed_now = t


def today() -> date:
    return now().astimezone(tz()).date()


def owner_emails() -> set[str]:
    return {e.strip().lower() for e in (env("OWNER_EMAIL", "") or "").split(",") if e.strip()}


def magic_mode() -> bool:
    return bool(env("RESEND_API_KEY") and owner_emails())


def pixelstaff_base() -> str:
    return env("PIXELSTAFF_MCP_BASE", "https://mcp.pixelstaff.ai").rstrip("/")
