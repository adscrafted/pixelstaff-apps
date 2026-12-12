"""Acceptance tests 1-5: setup and auth."""
from datetime import timedelta

from crm import auth, config, db
from tests.conftest import NOW, login, post


def test_01_domain_entered_as_url_is_stored_bare(owner):
    r = post(owner, "settings_set", {"values": {"domain": "https://www.Seller.test/about?x=1"}})
    assert r.status_code == 200, r.text
    assert db.val("SELECT domain FROM settings") == "seller.test"


def test_02_no_session(client):
    for p in ("/", "/pipeline", "/records", "/ask", "/budget", "/log", "/settings", "/records/company/1"):
        r = client.get(p, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login", p
    assert client.post("/api/status", json={}).status_code == 401
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).status_code == 401  # reachable
    assert client.get("/v1").status_code == 401
    assert client.post("/in/nope", json={"email": "a@b.test"}).status_code == 404
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/login").status_code == 200


def test_03_admin_token_mode(client):
    printed = []
    tok = auth.ensure_admin_token(printer=printed.append)
    assert tok and len(printed) == 1 and tok in printed[0]
    assert auth.ensure_admin_token(printer=printed.append) is None and len(printed) == 1    # printed once
    stored = db.val("SELECT admin_token_hash FROM settings")
    assert stored == auth.h(tok) and tok not in stored
    r = client.post("/login", json={"token": "wrong"})
    assert r.status_code == 400 and "crm_session" not in client.cookies
    r = client.post("/login", json={"token": tok})
    assert r.status_code == 200
    cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith("crm_session=")][0]
    assert "httponly" in cookie.lower() and "samesite=lax" in cookie.lower()
    assert client.get("/", follow_redirects=False).status_code == 200
    for _ in range(5):
        client.post("/login", json={"token": "wrong"})
    r = client.post("/login", json={"token": tok})
    assert r.status_code == 400 and "Too many" in r.json()["error"]


def test_04_magic_link_mode(client, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "x")
    monkeypatch.setenv("OWNER_EMAIL", "owner@seller.test")
    sent = []
    auth.set_sender(lambda to, subject, text: sent.append((to, text)))
    a = client.post("/login", json={"email": "owner@seller.test"})
    b = client.post("/login", json={"email": "stranger@else.test"})
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert len(sent) == 1 and sent[0][0] == "owner@seller.test"
    link = sent[0][1].split("/login/magic?t=")[1].split()[0]
    r = client.get(f"/login/magic?t={link}", follow_redirects=False)
    assert r.status_code == 303 and "crm_session" in r.cookies
    client.cookies.clear()
    assert client.get(f"/login/magic?t={link}", follow_redirects=False).status_code == 400     # once only
    client.post("/login", json={"email": "owner@seller.test"})
    link2 = sent[1][1].split("/login/magic?t=")[1].split()[0]
    config.set_now(NOW + timedelta(minutes=16))
    assert client.get(f"/login/magic?t={link2}", follow_redirects=False).status_code == 400    # expired


def test_05_csrf_origin_and_logout(client):
    login(client)
    assert client.post("/api/status", json={}).status_code == 403                     # no CSRF header
    tok = client.cookies.get("crm_csrf")
    assert client.post("/api/status", json={}, headers={"x-csrf-token": tok, "origin": "https://evil.test"}
                       ).status_code == 403
    assert client.post("/api/status", json={}, headers={"x-csrf-token": tok}).status_code == 200
    assert client.post("/logout", headers={"x-csrf-token": tok}).status_code == 200
    assert db.val("SELECT count(*) FROM sessions") == 0
    assert client.get("/", follow_redirects=False).status_code == 303
