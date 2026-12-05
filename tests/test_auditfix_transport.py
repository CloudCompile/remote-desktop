"""Regression tests for the transport audit findings (v2.7.x).

- audio: the grace-timer stop self-deadlocked on the capture lock; shared
  captures were keyed by raw bitrate (one ffmpeg + audio device per
  adaptive-quality step) with no cap.
- vncproxy: the pong was framed with a one-byte length (invalid above 125
  bytes, ValueError above 255) and the wakeup socketpair was created
  outside the try/finally that closes it.
"""

import os
import socket
import threading
import time
import types

import pytest

from remote_desktop import audio, config, limits, vncproxy


# --------------------------------------------------------------- fakes


class FakeProc:
    """Stand-in for the ffmpeg child: its stdout stays silent until killed."""

    def __init__(self, hold=None):
        self.stdout = self
        self.hold = hold or threading.Event()
        self.pid = 4242
        self.returncode = None
        self.killed = False

    def read1(self, n):
        self.hold.wait()
        return b""

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.hold.set()

    def wait(self, timeout=None):
        self.returncode = -9
        return -9

    def poll(self):
        return self.returncode


@pytest.fixture
def fake_audio(monkeypatch):
    started = []

    def fake_spawn(cmd, **kw):
        started.append(cmd)
        return FakeProc()

    monkeypatch.setattr(audio.procs, "spawn_stream", fake_spawn)
    monkeypatch.setattr(config, "AUDIO_SHARED", True)
    audio._captures.clear()
    yield started
    for cap in list(audio._captures.values()):
        cap.stop()
    audio._captures.clear()


# ----------------------------------------------------------------- audio


def test_grace_stop_of_idle_capture_does_not_self_deadlock(fake_audio):
    """stop-if-idle used to call stop() while holding the (non-reentrant)
    capture lock, so the timer thread hung forever with the lock held."""
    cap, _ = audio.acquire_capture("s", "opus", 96_000)
    done = threading.Event()

    def grace():
        cap.stop_if_idle()
        done.set()

    t = threading.Thread(target=grace, daemon=True)
    t.start()
    assert done.wait(2.0), "grace-timer stop deadlocked on its own lock"
    assert cap.dead is True
    assert cap.key not in audio._captures


def test_maybe_stop_capture_returns_under_a_timeout(fake_audio):
    cap, _ = audio.acquire_capture("s", "opus", 96_000)
    done = threading.Event()
    threading.Thread(target=lambda: (audio._maybe_stop_capture(cap.key), done.set()), daemon=True).start()
    assert done.wait(2.0)
    assert cap.dead is True


def test_shared_captures_snap_to_one_tier(fake_audio):
    assert audio.shared_tier(100_000) == 96_000
    assert audio.shared_tier(101_000) == 96_000
    assert audio.shared_tier(10_000) == 48_000
    assert audio.shared_tier(None) == 96_000
    assert audio.shared_tier(200_000) == 160_000
    assert audio.shared_tier(999_999) == 320_000

    a, _ = audio.acquire_capture("s", "opus", 96_000)
    b, _ = audio.acquire_capture("s", "opus", 100_000)
    c, _ = audio.acquire_capture("s", "opus", 101_000)
    assert a is b is c, "distinct requested bitrates within one tier must share an encoder"
    assert len(fake_audio) == 1
    assert "-b:a 96000" in " ".join(fake_audio[0])


def test_shared_capture_count_is_capped(fake_audio, monkeypatch):
    monkeypatch.setattr(audio, "SHARED_CAPTURES_MAX", 2)
    a, _ = audio.acquire_capture("s1", "opus", 96_000)
    b, _ = audio.acquire_capture("s2", "opus", 96_000)
    a.attach()  # busy encoders: nothing is reapable
    b.attach()
    refused, mime = audio.acquire_capture("s3", "opus", 96_000)
    assert (refused, mime) == (None, None)
    assert len(fake_audio) == 2
    assert "too many shared captures" in audio.last_error()


def test_cap_reaps_idle_captures_instead_of_refusing(fake_audio, monkeypatch):
    monkeypatch.setattr(audio, "SHARED_CAPTURES_MAX", 2)
    a, _ = audio.acquire_capture("s1", "opus", 96_000)
    b, _ = audio.acquire_capture("s2", "opus", 96_000)
    c, _ = audio.acquire_capture("s3", "opus", 96_000)
    assert c is not None and a.dead and b.dead
    assert len(fake_audio) == 3


# ------------------------------------------------------------- websocket


def test_pong_frames_use_valid_rfc6455_control_framing():
    assert vncproxy._ws_control_frame(0xA, b"hi") == b"\x8a\x02hi"
    assert vncproxy._ws_control_frame(0xA, b"") == b"\x8a\x00"
    big = b"z" * 125
    fr = vncproxy._ws_control_frame(0xA, big)
    assert fr[:2] == b"\x8a\x7d" and fr[2:] == big
    with pytest.raises(ValueError):
        vncproxy._ws_control_frame(0xA, b"x" * 126)


def test_ping_reply_refuses_oversized_payloads():
    assert vncproxy._ping_reply(b"keepalive") == b"\x8a\x09keepalive"
    # the old inline bytes((0x8A, len(payload))) would emit b"\x8a\x7e" for
    # this (0x7e announces a 2-byte length that is not there)
    assert vncproxy._ping_reply(b"x" * 126) is None
    assert vncproxy._ping_reply(b"x" * 300) is None


class _BoomThread:
    """threading.Thread stand-in whose start() fails."""

    def __init__(self, *a, **kw):
        self.daemon = bool(kw.get("daemon"))

    def start(self):
        raise RuntimeError("thread start failed")

    def join(self, timeout=None):
        raise RuntimeError("cannot join thread before it is started")

    def is_alive(self):
        return False


def _fake_handler(sock):
    class Handler:
        headers = {"Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Connection": "Upgrade"}
        client_address = ("127.0.0.1", 43210)
        close_connection = False

        def __init__(self):
            self.connection = sock
            self.rfile = sock.makefile("rb")
            self.wfile = sock.makefile("wb", buffering=0)
            self.replies = []

        def _authed(self):
            return True

        def _json(self, code, obj):
            self.replies.append((code, obj))

        def send_response(self, code):
            pass

        def send_header(self, key, value):
            pass

        def end_headers(self):
            pass

    return Handler()


def _fd_count():
    return len(os.listdir("/proc/self/fd"))


def _warm_log():
    """The logger opens its file lazily on the first line; count fds after."""
    from remote_desktop import logging as rdlog

    rdlog.log("fd baseline")


def test_proxy_setup_failure_leaks_no_descriptors_or_slots(monkeypatch):
    _warm_log()
    before = _fd_count()
    upstream_r, upstream_w = socket.socketpair()
    client_r, client_w = socket.socketpair()
    handler = _fake_handler(client_w)
    released = []
    monkeypatch.setattr(vncproxy, "_connect_authenticated", lambda pw, **kw: upstream_w)
    monkeypatch.setattr(config, "VNC_PASSWORD", "")
    monkeypatch.setattr(limits, "gate", lambda *a, **k: True)
    monkeypatch.setattr(limits, "release", lambda kind, *a, **k: released.append(kind))
    # the wakeup socketpair is created before the reader thread: make the
    # thread start fail, which is the setup window that used to leak it
    monkeypatch.setattr(
        vncproxy,
        "threading",
        types.SimpleNamespace(Thread=_BoomThread, Event=threading.Event, Lock=threading.Lock),
    )
    try:
        vncproxy.websocket_proxy(handler)
    finally:
        handler.rfile.close()
        handler.wfile.close()
        for s in (client_w, client_r, upstream_w, upstream_r):
            try:
                s.close()
            except OSError:
                pass
    assert _fd_count() == before, "socketpair descriptors leaked on a failed proxy setup"
    assert released == ["ws"], "the websocket slot must be released on a failed setup"


def test_proxy_still_closes_cleanly_after_a_short_run(monkeypatch):
    """Happy path: a client close ends the proxy with nothing left behind."""
    _warm_log()
    before = _fd_count()
    upstream_r, upstream_w = socket.socketpair()
    client_r, client_w = socket.socketpair()
    handler = _fake_handler(client_w)
    released = []
    monkeypatch.setattr(vncproxy, "_connect_authenticated", lambda pw, **kw: upstream_w)
    monkeypatch.setattr(config, "VNC_PASSWORD", "")
    monkeypatch.setattr(limits, "gate", lambda *a, **k: True)
    monkeypatch.setattr(limits, "release", lambda kind, *a, **k: released.append(kind))
    # a masked, empty close frame from the client end: the reader ends
    # and the pump stops (the server reads handler.connection = client_w)
    client_r.sendall(b"\x88\x80\x00\x00\x00\x00")
    try:
        vncproxy.websocket_proxy(handler)
    finally:
        handler.rfile.close()
        handler.wfile.close()
        for s in (client_w, client_r, upstream_w, upstream_r):
            try:
                s.close()
            except OSError:
                pass
    time.sleep(0.05)
    assert _fd_count() == before
    assert released == ["ws"]
