"""Acceptance tests 6-10: connections adapter and model adapter."""
from datetime import timedelta

import pytest

from crm import db, mailcal, model, observe
from crm.records import price
from tests.conftest import NOW, mail, post


def test_06_connect_mail_pending_then_active(owner, mcp):
    r = post(owner, "connect", {"kind": "mail"}).json()
    assert r["link"] == "https://connect.test/gmail" and r["status"] == "pending"
    assert db.val("SELECT status FROM connections WHERE id = %s", r["connection"]) == "pending"
    assert observe.refresh_pending() == []                    # not signed in yet
    mcp.accounts["gmail"].append({"account": "acc-1", "name": "Me@Seller.test"})
    post(owner, "refresh_connections")
    c = db.one("SELECT * FROM connections WHERE id = %s", r["connection"])
    assert c["status"] == "active" and c["address"] == "me@seller.test" and c["account"] == "acc-1"


def test_07_mail_adapter_bearer_paging_threads_and_two_step_draft(mcp):
    mcp.page = 2
    mcp.messages = [mail(i, "a@buyer.test", "me@seller.test", f"s{i}", f"body {i}", thread="T1" if i < 3 else None)
                    for i in range(5)]
    api = mailcal.adapter("acc-1")
    got, cur = [], None
    while True:
        batch, cur = api.list_messages("after:1", cur)
        got += batch
        if not cur:
            break
    assert len(got) == 5 and all("body" not in m for m in got)
    assert {c["auth"] for c in mcp.calls} == {"Bearer psk_test"}
    assert all(c["args"].get("account") == "acc-1" for c in mcp.calls)
    thread = api.get_thread("T1")
    assert [m["body"] for m in thread] == ["body 0", "body 1", "body 2"]
    did = api.create_draft("a@buyer.test", "Re: s1", "Hello", "m1")
    assert did == "draft-1"
    drafts = [c for c in mcp.calls if c["tool"] == "create_draft"]
    assert drafts[0]["args"]["preview"] is True and drafts[1]["args"]["preview"] is False
    assert drafts[1]["args"]["preview_token"] == "pt-1"
    assert mcp.drafts[0]["to"] == ["a@buyer.test"]


def test_08_calendar_windows_split(mcp):
    api = mailcal.adapter()
    api.list_events(NOW - timedelta(days=30), NOW + timedelta(days=100))
    calls = [c for c in mcp.calls if c["tool"] == "list_events"]
    assert len(calls) == 3
    from datetime import datetime
    for c in calls:
        span = datetime.fromisoformat(c["args"]["time_max"]) - datetime.fromisoformat(c["args"]["time_min"])
        assert span <= timedelta(days=60)


@pytest.mark.parametrize("tool", ["send_message", "send_draft", "reply", "label_messages", "archive", "delete"])
def test_09_adapter_refuses_send_tools(mcp, tool):
    with pytest.raises(mailcal.MCPError, match="allow-list"):
        mailcal.adapter().call("gmail", tool, {"to": "x@y.test"})
    assert mcp.calls == []        # refused before any network call


def test_10_model_adapter(llm):
    llm.replies = ['Sure, here it is:\n```json\n{"facts": [{"kind": "signal"}]}\n``` hope that helps',
                   ({"partial": 1}, "max_tokens")]
    c = model.client()
    obj, usage = c.json("sys", "user", model="claude-haiku-5-5")
    assert obj == {"facts": [{"kind": "signal"}]}
    assert llm.requests[0]["body"]["model"] == "claude-haiku-5-5"
    assert llm.requests[0]["headers"]["x-api-key"] == "test-key"
    assert usage["cost"] == float(price("claude-haiku-5-5", {"input_tokens": 1000, "output_tokens": 200}))
    assert usage["cost"] == pytest.approx((1000 * 10 + 200 * 50) / 1_000_000)
    with pytest.raises(model.ModelError, match="token limit") as e:
        c.json("sys", "user")
    assert e.value.usage["model"] == "claude-sonnet-5-5"           # the configured default model was sent
    assert llm.requests[1]["body"]["model"] == "claude-sonnet-5-5"
