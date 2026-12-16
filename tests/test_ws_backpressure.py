"""Websocket backpressure and buffer reuse tests (#29)."""

import struct
import time

from remote_desktop import vncproxy
from remote_desktop.ws import _ws_frame


def test_pending_takes_and_reuses():
    p = vncproxy._Pending(1024)
    assert p.take() is None
    assert p.extend(b"abc") is True
    assert p.extend(b"def") is True
    assert p.take() == b"abcdef"
    assert len(p) == 0
    assert p.take() is None


def test_pending_high_water_rejects():
    p = vncproxy._Pending(16)
    assert p.extend(b"x" * 16) is True
    # 4 more bytes would cross the high-water mark -> rejected, buffer intact
    assert p.extend(b"y" * 4) is False
    assert p.take() == b"x" * 16
    assert len(p) == 0


def test_pending_accumulates_past_limit_only_after_drain():
    p = vncproxy._Pending(10)
    assert p.extend(b"a" * 10) is True
    assert p.extend(b"b") is False
    assert p.take() == b"a" * 10
    assert p.extend(b"b" * 10) is True


def test_ws_frame_shapes():
    assert _ws_frame(b"hi") == b"\x82\x02hi"
    big = b"z" * 70000
    fr = _ws_frame(big)
    assert fr[0] == 0x82 and fr[1] == 127
    assert struct.unpack(">Q", fr[2:10])[0] == len(big)


def test_close_frame_carries_code_and_reason():
    fr = vncproxy.ws._ws_close_frame(1013, b"vnc-unavailable")
    assert fr[0] == 0x88
    assert struct.unpack(">H", fr[2:4])[0] == 1013
    assert fr[4:] == b"vnc-unavailable"


def test_stats_snapshot_keys():
    snap = vncproxy.stats_snapshot()
    for key in ("active", "opened", "closed", "tx_bytes", "rx_bytes", "dropped_bytes", "slow_drops", "reconnects"):
        assert key in snap


def _pump_harness():
    """Sockets + buffers for driving _pump directly in a thread."""
    import socket
    import threading
    import types

    upstream_r, upstream_w = socket.socketpair()
    client_r, client_w = socket.socketpair()
    wake_r, wake_w = socket.socketpair()
    wake_r.setblocking(False)
    wake_w.setblocking(False)
    handler = types.SimpleNamespace(
        connection=client_w,
        wfile=client_w.makefile("wb", buffering=0),
        client_address=("127.0.0.1", 0),
    )
    stop = threading.Event()
    c2s = vncproxy._Pending(65536)
    c2c = vncproxy._Pending(65536)
    t = threading.Thread(
        target=vncproxy._pump,
        args=(handler, upstream_w, c2s, c2c, threading.Lock(), stop, [time.time()], [0.0], wake_r),
        daemon=True,
    )
    return {
        "socks": (upstream_r, upstream_w, client_r, client_w, wake_r, wake_w),
        "handler": handler,
        "stop": stop,
        "c2s": c2s,
        "c2c": c2c,
        "thread": t,
        "wake_w": wake_w,
    }


def test_pump_forwards_input_without_waiting_for_the_tick():
    """A buffered pointer/key event must reach VNC immediately, not on the
    next 0.5 s select() timeout (the old up-to-500 ms click stall)."""
    h = _pump_harness()
    h["thread"].start()
    time.sleep(0.05)  # park the pump inside the long select()
    try:
        t0 = time.monotonic()
        h["c2s"].extend(b"pointer-event")
        vncproxy._wake(h["wake_w"])
        h["socks"][0].settimeout(0.25)
        assert h["socks"][0].recv(64) == b"pointer-event"
        assert time.monotonic() - t0 < 0.25
    finally:
        h["stop"].set()
        vncproxy._wake(h["wake_w"])
        h["thread"].join(timeout=1)
        assert not h["thread"].is_alive()
        for s in h["socks"]:
            s.close()


def test_pump_still_forwards_upstream_frames_and_control_replies():
    h = _pump_harness()
    h["thread"].start()
    try:
        h["socks"][0].sendall(b"\x01\x02")
        h["socks"][2].settimeout(0.5)
        assert h["socks"][2].recv(64) == _ws_frame(b"\x01\x02")
        # pong queued by the reader is flushed on the same wakeup
        h["c2c"].extend(b"\x8a\x01p")
        vncproxy._wake(h["wake_w"])
        assert h["socks"][2].recv(64) == b"\x8a\x01p"
    finally:
        h["stop"].set()
        vncproxy._wake(h["wake_w"])
        h["thread"].join(timeout=1)
        for s in h["socks"]:
            s.close()


def test_shutdown_all_safe_with_no_clients():
    assert vncproxy.shutdown_all() == 0


def test_clients_empty_without_sessions():
    assert vncproxy.clients() == []


def test_clients_reports_peer_addresses():
    class _H:
        client_address = ("10.0.0.2", 5555)

    h = _H()
    with vncproxy._live_lock:
        vncproxy._live.add(h)
    try:
        assert vncproxy.clients() == [{"peer": "10.0.0.2"}]
    finally:
        with vncproxy._live_lock:
            vncproxy._live.discard(h)
