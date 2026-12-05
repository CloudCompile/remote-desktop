"""Regression tests for the audit's server-side auth/session/routing defects.

Covers (each reproduced twice in the audit):

- logout only cleared the cookie, so a copied token stayed valid for its TTL,
- a disabled account kept working through an existing session/token,
- 2FA enrolment had no password step-up (a hijacked session could enrol),
- a successful login cleared the whole per-IP failure window (spray reset),
- over-cap connections got a RST instead of the 503 (accept loop stalled),
- the audio concurrency slot leaked when the capture could not be acquired,
- GET /api/vnc/clients handed every viewer the peers' addresses.

Real server subprocess (same harness as test_integration) + a few unit
checks for paths that cannot be reached over HTTP (legacy sid-less tokens).
"""

import json
import socket
import time
import urllib.request

import pytest

from remote_desktop import auth, limits, server, totp
from test_integration import TEST_HASH, TEST_PASSWORD, Server, _free_port


def _passfile(tmp_path):
    p = tmp_path / ".passhash"
    p.write_text(TEST_HASH + "\n")
    return p


@pytest.fixture(scope="module")
def srv(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("auditfix-server")
    s = Server(tmp_path, _free_port(), _free_port(), _passfile(tmp_path))
    s.start()
    yield s
    rc = s.stop()
    assert rc == 0, f"server did not exit cleanly (rc={rc})\n{s.log_tail()}"


class _TinyServer(Server):
    """Same box with a 2-connection cap, for the over-cap 503 path."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.env["RD_MAX_CONNECTIONS"] = "2"


@pytest.fixture(scope="module")
def tiny(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("auditfix-cap")
    s = _TinyServer(tmp_path, _free_port(), _free_port(), _passfile(tmp_path))
    s.start()
    yield s
    rc = s.stop()
    assert rc == 0, f"server did not exit cleanly (rc={rc})\n{s.log_tail()}"


def _login(s, user="admin", password=TEST_PASSWORD, ip="203.0.113.10"):
    code, headers, body = s.request("/api/login", data={"username": user, "password": password}, ip=ip)
    assert code == 200, body
    return headers["Set-Cookie"].split(";")[0], json.loads(body)["csrf"]


def _create_user(s, admin_cookie, name, password="rd-audit-password", role="operator"):
    code, _, body = s.request(
        "/api/admin/user",
        cookie=admin_cookie,
        data={"action": "create", "username": name, "password": password, "role": role},
    )
    assert code in (200, 400), body  # 400 == already created by an earlier test
    return name, password


# --------------------------------------------------------------- logout revocation


def test_logout_revokes_the_session_server_side(srv):
    cookie, _ = _login(srv, ip="203.0.113.21")
    assert srv.request("/api/auth_check", cookie=cookie)[0] == 200
    code, _, _ = srv.request("/api/logout", cookie=cookie, method="POST")
    assert code == 200
    # the same token must be dead server-side, not just unset in the browser
    assert srv.request("/api/auth_check", cookie=cookie)[0] == 401


def test_logout_without_a_session_is_still_a_noop(srv):
    code, _, _ = srv.request("/api/logout", method="POST")
    assert code == 200


# --------------------------------------------------------------- live account status


def test_disabling_an_account_kills_its_live_session(srv):
    admin_cookie, _ = _login(srv, ip="203.0.113.22")
    name, pw = _create_user(srv, admin_cookie, "bob-audit")
    cookie, _ = _login(srv, user=name, password=pw, ip="203.0.113.23")
    assert srv.request("/api/auth_check", cookie=cookie)[0] == 200
    code, _, body = srv.request(
        "/api/admin/user", cookie=admin_cookie, data={"action": "status", "username": name, "status": "disabled"}
    )
    assert code == 200, body
    assert srv.request("/api/auth_check", cookie=cookie)[0] == 401


class _BareHandler(server.Handler):
    """A Handler without a socket: enough for the auth path."""

    def __init__(self):
        self.headers = {}
        self.client_address = ("127.0.0.1", 1)


def test_authed_rejects_a_disabled_account_even_for_a_legacy_token(monkeypatch):
    """A sid-less (pre-2.6) token is not in the session registry, so revoking
    sessions cannot reach it; the per-request status check must."""

    h = _BareHandler()
    monkeypatch.setattr(auth, "_parse_cookie", lambda handler, name: "legacy-token")
    monkeypatch.setattr(auth, "_verify_token", lambda tok: True)
    monkeypatch.setattr(auth, "sid_of", lambda tok: "")
    monkeypatch.setattr(auth, "user_of", lambda tok: "ghost")
    monkeypatch.setattr(server.users, "role", lambda user: "admin")
    monkeypatch.setattr(server.users, "store_exists", lambda: True)
    monkeypatch.setattr(server.users, "is_active", lambda user: False)
    monkeypatch.setattr(server.audit, "event", lambda *a, **kw: None)
    assert h._authed() is False


def test_authed_keeps_the_legacy_no_store_deployment_working(monkeypatch):
    h = _BareHandler()
    monkeypatch.setattr(auth, "_parse_cookie", lambda handler, name: "tok")
    monkeypatch.setattr(auth, "_verify_token", lambda tok: True)
    monkeypatch.setattr(auth, "sid_of", lambda tok: "")
    monkeypatch.setattr(auth, "user_of", lambda tok: "admin")
    monkeypatch.setattr(server.users, "role", lambda user: "admin")
    monkeypatch.setattr(server.users, "store_exists", lambda: False)  # .passhash only
    monkeypatch.setattr(server.users, "is_active", lambda user: False)
    assert h._authed() is True


# --------------------------------------------------------------- 2FA step-up


def test_2fa_setup_and_enable_require_the_current_password(srv):
    admin_cookie, _ = _login(srv, ip="203.0.113.24")
    name, pw = _create_user(srv, admin_cookie, "totp-audit")
    cookie, _ = _login(srv, user=name, password=pw, ip="203.0.113.25")

    code, _, body = srv.request("/api/2fa/setup", cookie=cookie, data={})
    assert code == 401, body
    assert json.loads(body).get("needs_password") is True

    code, _, body = srv.request("/api/2fa/setup", cookie=cookie, data={"password": pw})
    assert code == 200, body
    secret = json.loads(body)["secret"]

    code, _, body = srv.request("/api/2fa/enable", cookie=cookie, data={"code": totp.totp_at(secret)})
    assert code == 401, body  # password step-up missing

    code, _, body = srv.request("/api/2fa/enable", cookie=cookie, data={"password": pw, "code": totp.totp_at(secret)})
    assert code == 200, body
    assert json.loads(body)["recovery_codes"]


# --------------------------------------------------------------- login rate limiting


def test_success_does_not_clear_the_ip_failure_window(srv):
    ip = "203.0.113.31"
    for _ in range(4):  # four failures on this address
        code, _, _ = srv.request("/api/login", data={"username": "spray-a", "password": "wrong"}, ip=ip)
        assert code == 401
    # a DIFFERENT account logging in successfully from the same address must
    # not launder the attacker's failure budget
    _login(srv, ip=ip)
    code, _, _ = srv.request("/api/login", data={"username": "spray-b", "password": "wrong"}, ip=ip)
    assert code == 401  # fifth failure of the window
    code, _, _ = srv.request("/api/login", data={"username": "admin", "password": TEST_PASSWORD}, ip=ip)
    assert code == 429  # the address is locked out, valid credentials or not


def test_distributed_spray_against_one_account_is_throttled(srv):
    for i in range(server.ACCOUNT_MAX_ATTEMPTS):  # one failure per address
        code, _, _ = srv.request(
            "/api/login", data={"username": "victim-audit", "password": "wrong"}, ip=f"198.51.100.{60 + i}"
        )
        assert code == 401
    # a brand-new address has a clean IP window, but the account does not
    code, _, _ = srv.request("/api/login", data={"username": "victim-audit", "password": "wrong"}, ip="198.51.100.99")
    assert code == 429


# --------------------------------------------------------------- over-cap 503


def test_over_cap_connection_gets_a_real_503_without_stalling_accept(tiny):
    idle = []
    for _ in range(2):  # fill both slots with clients that never speak
        idle.append(socket.create_connection(("127.0.0.1", tiny.port), timeout=5))
    time.sleep(0.5)  # let the accept loop hand both to handler threads

    extra = socket.create_connection(("127.0.0.1", tiny.port), timeout=10)
    started = time.time()
    # a request WITH a body: the server answers before reading it, which is
    # exactly the case that used to end in a RST that discarded the 503
    extra.sendall(b"POST /api/upload HTTP/1.1\r\nHost: x\r\nContent-Length: 32768\r\n\r\n" + b"x" * 32768)
    data = b""
    extra.settimeout(5)
    try:
        while b"\r\n\r\n" not in data:
            chunk = extra.recv(4096)
            if not chunk:
                break
            data += chunk
    except socket.timeout:
        pytest.fail(f"over-cap connection got no answer (stalled accept loop): {data!r}")
    finally:
        extra.close()
    assert data.split(b"\r\n")[0].startswith(b"HTTP/1.1 503"), data
    assert b"Retry-After" in data
    assert time.time() - started < 3.0, "the 503 must not wait for a slow drain"

    for s in idle:
        s.close()
    deadline = time.time() + 10
    while time.time() < deadline:  # the accept loop is still alive and serves
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{tiny.port}/api/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    pytest.fail("server did not recover after the over-cap connections closed")


# --------------------------------------------------------------- audio slot


def test_audio_slot_is_released_when_the_capture_fails(monkeypatch):
    class Fake:
        path = "/api/audio.raw"

        def _json(self, code, payload, extra=None):  # pragma: no cover - not reached
            raise AssertionError("no JSON response expected")

    def boom(*a, **kw):
        raise RuntimeError("encoder unavailable")

    monkeypatch.setattr(server.audio, "audio_source", lambda: "monitor")
    monkeypatch.setattr(server.audio, "acquire_capture", boom)
    before = limits.counts()["audio"]
    with pytest.raises(RuntimeError):
        server.Handler._stream_audio(Fake(), "raw")
    assert limits.counts()["audio"] == before


# --------------------------------------------------------------- vnc clients


def test_vnc_clients_never_leaks_peer_addresses(srv):
    cookie, _ = _login(srv, ip="203.0.113.26")
    code, _, body = srv.request("/api/vnc/clients", cookie=cookie)
    assert code == 200, body
    payload = json.loads(body)
    assert payload["count"] == len(payload["clients"])
    assert "peer" not in body.decode()
