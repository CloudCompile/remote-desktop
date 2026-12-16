"""VNC websocket proxy: /websockify — RFC6455 websocket to VNC TCP.

Ownership: the client-side websocket for the VNC stream. Design notes in
ADR-0003 (websocket-to-TCP proxy) and ADR-0001 (one process, one port).

Reliability (#29, #39):
- Backpressure: client->upstream bytes buffer through a bounded
  bytearray; a peer that lets its buffer exceed RD_WS_HIGH_WATER
  (default 4 MiB), a frame larger than RD_WS_MAX_MESSAGE, or one that is
  not writable for RD_WS_SEND_TIMEOUT seconds is dropped, so a slow
  mobile client can never balloon server memory. Upstream->client bytes
  are forwarded immediately (blocking write, bounded by kernel buffers)
  so no unbounded internal queue exists in that direction either.
- Buffer reuse: the pending buffers are bytearrays reused across frames
  instead of per-frame allocations.
- Reconnect: if the VNC (upstream) connection dies while the client
  websocket is still open, the proxy retries connecting up to
  RD_VNC_RETRIES times with short backoff. Client frames are buffered
  during the window and sent in order to whichever upstream connection
  is current — no bytes are replayed out of order. If every attempt
  fails, the client is closed with a clear close code (1013).
- The UI-side "reconnecting" state is owned by web/ (noVNC reconnects at
  a higher level); this module just closes the client cleanly on give-up.
"""

import select
import socket
import threading
import time

from . import config, limits, logging as log, windows, ws

_stats_lock = threading.Lock()
_stats = {
    "active": 0,
    "opened": 0,
    "closed": 0,
    "tx_bytes": 0,
    "rx_bytes": 0,
    "dropped_bytes": 0,
    "slow_drops": 0,
    "reconnects": 0,
}

_live_lock = threading.Lock()
_live = set()  # handlers with an upgraded client socket (shutdown support, #25)

_PEEK = 65536  # upstream read chunk
_SELECT_TICK = 0.5  # loop tick
_BACKOFF_MAX = 4.0
WS_CONTROL_MAX = 125  # RFC 6455 §5.5: control-frame payload limit


def _ws_control_frame(opcode, payload=b""):
    """Server->client control frame: FIN set, unmasked, 7-bit length.

    The pong used to be assembled inline as `bytes((0x8A, len(payload)))`,
    which is only correct for a payload of at most 125 bytes. A 126-byte
    payload emits the extended-length marker with no length bytes behind
    it, so the client reads the payload as a length and loses frame sync;
    a payload over 255 raises ValueError inside the reader thread, which
    silently killed the connection (its half-open detection too).
    """
    payload = bytes(payload or b"")
    if len(payload) > WS_CONTROL_MAX:
        raise ValueError("websocket control payload exceeds 125 bytes")
    return bytes((0x80 | opcode, len(payload))) + payload


def _ping_reply(payload):
    """Pong bytes for a client ping, or None when the ping breaks the
    control-frame size limit (the caller then closes with 1002)."""
    if len(payload) > WS_CONTROL_MAX:
        return None
    return _ws_control_frame(0xA, payload)


# Liveness (#28): a VNC session is legitimately silent — a viewer watching a
# still desktop sends nothing for hours — so silence alone must not close it.
# A websocket ping is answered by the browser's network stack even when the
# tab is in the background; only a client that stops answering is dead.
_PING_IDLE = max(5.0, min(20.0, config.WS_IDLE_TIMEOUT / 3.0))
_PONG_TIMEOUT = max(_PING_IDLE + 5.0, min(45.0, float(config.WS_IDLE_TIMEOUT)))


def stats_snapshot():
    with _stats_lock:
        return dict(_stats)


def clients():
    """Active websocket proxies — one per connected browser tab.

    Used by the client's geometry guard so a phone reconnect cannot resize
    the shared desktop out from under another viewer (Phase 3, docs/MOBILE.md).
    """
    with _live_lock:
        handlers = list(_live)
    out = []
    for h in handlers:
        try:
            peer = h.client_address[0]
        except Exception:
            peer = "?"
        out.append({"peer": peer})
    return out


def _bump(key, n=1):
    with _stats_lock:
        _stats[key] += n


class _Pending:
    """Bounded FIFO of bytes with buffer reuse (#29)."""

    __slots__ = ("buf", "limit")

    def __init__(self, limit):
        self.buf = bytearray()
        self.limit = limit

    def extend(self, data):
        """Append data; returns False (buffer unchanged) when the append
        would cross the high-water mark — the caller drops the peer."""
        if len(self.buf) + len(data) > self.limit:
            return False
        self.buf += data
        return True

    def prepend(self, data):
        """Put bytes back at the FRONT (push-back after a failed upstream
        send, so a reconnect retries them first — order preserved)."""
        self.buf[:0] = data

    def take(self):
        """Detach the whole buffer (reusing its allocation); None if empty."""
        if not self.buf:
            return None
        out = bytes(self.buf)
        self.buf.clear()
        return out

    def __len__(self):
        return len(self.buf)


def _connect(timeout=5):
    sock = socket.create_connection((config.VNC_HOST, config.VNC_PORT), timeout=timeout)
    try:
        # remote-desktop input is tiny, frequent frames: never let Nagle
        # hold a pointer/key event waiting for an ACK (#latency)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    return sock


# ---------------------------------------------------------------- VNC auth (#122)


class VncAuthError(Exception):
    """Upstream VNC refused or lacked the configured authentication.
    Fail closed: the proxy connection is dropped (#122)."""


def _vnc_recv_exact(target, n, what):
    buf = b""
    target.settimeout(5)
    while len(buf) < n:
        chunk = target.recv(n - len(buf))
        if not chunk:
            raise VncAuthError(f"upstream closed during VNC handshake ({what})")
        buf += chunk
    return buf


def _vnc_upstream_handshake(target, password):
    """Perform the RFB version/security handshake with the upstream and
    authenticate with the configured VNC password (classic VNC auth,
    security type 2, #122). Returns the negotiated version line.

    Fail closed (#122): when a password is configured the upstream MUST
    offer VNC auth and the result must be OK, or the connection dies."""
    from . import _des

    ver = _vnc_recv_exact(target, 12, "version")
    if not ver.startswith(b"RFB "):
        raise VncAuthError("upstream did not speak RFB")
    target.sendall(b"RFB 003.008\n")
    n = _vnc_recv_exact(target, 1, "security types")[0]
    types = set(_vnc_recv_exact(target, n, "security type list"))
    if 2 not in types:
        raise VncAuthError(
            "upstream VNC offers no password authentication (security type 2 missing); "
            "a configured VNC_PASSWORD would be silently unused — refusing (fail closed)"
        )
    target.sendall(b"\x02")
    challenge = _vnc_recv_exact(target, 16, "challenge")
    key = _des.vnc_key(password.encode())
    response = b"".join(_des.encrypt_block(key, challenge[i : i + 8]) for i in (0, 8))
    target.sendall(response)
    result = int.from_bytes(_vnc_recv_exact(target, 4, "security result"), "big")
    if result != 0:
        # 1 = failed, 2 = too many
        raise VncAuthError(
            "upstream VNC rejected the configured password" + (" (too many tries)" if result == 2 else "")
        )
    return ver


def _vnc_client_handshake(handler, target):
    """Consume the CLIENT's RFB handshake and answer it ourselves
    (security type None — the proxy already authenticated upstream),
    relay ClientInit/ServerInit, then leave the rest raw (#122)."""
    client = handler.connection
    client.settimeout(10)
    ver = b""
    while not ver.endswith(b"\n"):
        chunk = client.recv(12 - len(ver))
        if not chunk:
            raise VncAuthError("client closed during VNC handshake")
        ver += chunk
    target.sendall(b"RFB 003.008\n")
    # offer exactly one security type: None (proxy-side auth is done)
    client.sendall(b"\x01\x01")
    client.recv(1)  # the client's choice (must be 1; noVNC picks it)
    # ClientInit -> upstream
    init = client.recv(1)
    if not init:
        raise VncAuthError("client closed before ClientInit")
    target.sendall(init)
    # ServerInit: 24 fixed bytes + name
    server_init = _vnc_recv_exact(target, 24, "ServerInit")
    name_len = int.from_bytes(server_init[20:24], "big")
    name = _vnc_recv_exact(target, min(name_len, 4096), "ServerInit name") if name_len else b""
    client.sendall(b"RFB 003.008\n" + b"\x01\x01" + b"\x01" + server_init + name)


def _connect_authenticated(password, on_fail=None):
    """Connect (+ VNC-auth when configured, #122). Returns the socket or
    raises VncAuthError/socket error."""
    target = _connect()
    if password:
        try:
            _vnc_upstream_handshake(target, password)
        except Exception:
            try:
                target.close()
            except OSError:
                pass
            raise
    return target


def _client_writable(conn, timeout):
    try:
        _, w, _ = select.select([], [conn], [], timeout)
        return bool(w)
    except Exception:
        return False


def _send_to_client(handler, data):
    """Write one frame to the client websocket, bounded by the send
    timeout (#29). Returns False when the client is gone or too slow."""
    if not data:
        return True
    if not _client_writable(handler.connection, config.WS_SEND_TIMEOUT):
        return False
    try:
        handler.wfile.write(data)
        handler.wfile.flush()
    except Exception:
        return False
    _bump("tx_bytes", len(data))
    return True


def _wake(wake_w):
    """Nudge the pump thread that a buffer has input (#input-latency).

    Non-blocking: a full socket buffer already guarantees a pending wake,
    so dropping the byte is correct."""
    try:
        wake_w.send(b"\0")
    except (BlockingIOError, InterruptedError):
        pass
    except OSError:
        pass


def _drain(wake_r):
    """Consume pending wake bytes so select() blocks again."""
    try:
        while wake_r.recv(4096):
            pass
    except (BlockingIOError, InterruptedError):
        pass
    except OSError:
        pass


def _pump(handler, target, c2s, c2c, c2s_lock, stop, last_activity, last_ping, wake_r):
    """Move bytes for one upstream connection until it or the client ends.

    Returns 'upstream' when the upstream connection died (client may be
    kept for a reconnect), or 'client'/'idle' when the client side ends.
    Single-writer: only this thread writes to the client socket and the
    upstream socket, so byte order is preserved in both directions.

    Latency: select() also watches a wakeup socket that the reader thread
    writes to whenever it buffers client bytes. Without it, input waited
    for the next upstream frame (or up to _SELECT_TICK, 0.5 s on an idle
    desktop) before being forwarded — a click could sit half a second.
    """
    while not stop.is_set():
        # 1. flush buffered client frames to the upstream, in order
        with c2s_lock:
            up = c2s.take()
        if up is not None:
            try:
                target.sendall(up)
            except Exception:
                # upstream died mid-send: push the bytes back so the
                # reconnect sends them first — nothing is lost, order kept
                with c2s_lock:
                    c2s.prepend(up)
                return "upstream"
            _bump("rx_bytes", len(up))
            last_activity[0] = time.time()
        # 2. flush control replies (pongs/close) to the client
        ctrl = c2c.take()
        if ctrl is not None and not _send_to_client(handler, ctrl):
            stop.set()
            return "client"
        if stop.is_set():
            return "client"
        # 3. forward upstream bytes to the client; wake early for input
        try:
            ready, _, _ = select.select([target, wake_r], [], [], _SELECT_TICK)
            if wake_r in ready:
                _drain(wake_r)
                # flush the new input first, unless output is also ready
                # (never starve the framebuffer for a chatty client)
                if target not in ready:
                    continue
            if target in ready:
                data = target.recv(_PEEK)
                if not data:
                    return "upstream"
                last_activity[0] = time.time()
                if not _send_to_client(handler, ws._ws_frame(data)):
                    stop.set()
                    return "client"
        except Exception:
            return "upstream"
        # 4. liveness (#28): ask a quiet client to prove it is still there.
        #    Only silence that survives a ping means the connection is gone.
        now = time.time()
        if now - last_activity[0] > _PING_IDLE and now - last_ping[0] > _PING_IDLE:
            last_ping[0] = now
            if _send_to_client(handler, _ws_control_frame(0x9)):
                last_ping[1] = 0
            else:
                # One failed ping write is not a dead session: a suspended
                # phone can stall its socket and then recover. Two in a row,
                # or a peer that stops answering, ends it.
                last_ping[1] += 1
                if last_ping[1] >= 2:
                    stop.set()
                    return "client"
        if last_ping[0] and now - last_activity[0] > _PONG_TIMEOUT:
            log.log("ws proxy: client stopped answering pings", peer=handler.client_address[0])
            return "idle"
    return "client"


def websocket_proxy(handler):
    key = handler.headers.get("Sec-WebSocket-Key")
    if not key or "upgrade" not in (handler.headers.get("Connection", "") + "").lower():
        handler._json(400, {"error": "expected websocket upgrade"})
        return
    # #112/#125: the websocket proxy is an endpoint like any other — it
    # requires an authenticated session (checked BEFORE touching VNC).
    if not handler._authed():
        handler._json(401, {"ok": False, "error": "unauthorized"})
        return
    if not limits.gate(handler, "ws", "websocket proxies"):
        return
    # VNC auth (#122): when a VNC password is configured the proxy
    # performs the upstream RFB handshake itself (fail closed on any
    # auth problem) and answers the client's handshake with type None.
    password = config.VNC_PASSWORD
    try:
        target = _connect_authenticated(password)
    except VncAuthError as e:
        limits.release("ws")
        log.log(f"VNC auth failed: {e}", peer=handler.client_address[0])
        handler._json(502, {"error": f"VNC authentication failed: {e}"})
        return
    except Exception as e:
        limits.release("ws")
        log.log(f"VNC connect failed ({config.VNC_HOST}:{config.VNC_PORT}): {e}")
        handler._json(502, {"error": f"cannot reach VNC server {config.VNC_HOST}:{config.VNC_PORT}"})
        return
    if password:
        try:
            _vnc_client_handshake(handler, target)
        except Exception as e:
            limits.release("ws")
            try:
                target.close()
            except OSError:
                pass
            log.log(f"VNC client handshake failed: {e}", peer=handler.client_address[0])
            handler._json(502, {"error": "VNC handshake failed"})
            return

    handler.send_response(101)
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", ws._accept_key(key))
    handler.end_headers()
    handler.close_connection = True
    with _stats_lock:
        _stats["opened"] += 1
        _stats["active"] += 1
    with _live_lock:
        _live.add(handler)
    log.log(f"ws proxy open  {handler.client_address[0]} -> {config.VNC_HOST}:{config.VNC_PORT}")

    stop = threading.Event()
    # a close frame from the client means it is still alive to send its own
    # key releases; anything else (silence, a dead socket, a frozen tab) can
    # leave a modifier latched in X and nothing will ever release it
    client_said_bye = [False]
    # shared with the reader thread: any client frame (data, ping, pong or
    # close) proves the browser is still holding the connection open
    last_activity = [time.time()]
    c2s = _Pending(config.WS_HIGH_WATER)  # client -> upstream (buffered during reconnects)
    c2c = _Pending(config.WS_HIGH_WATER)  # control replies back to the client (pongs)
    c2s_lock = threading.Lock()
    reader = ws._WsReader(handler.rfile)

    def client_to_target(wake_w):
        """Reader thread: parse client frames into c2s (bounded). All socket
        writes happen on the pump thread, so frame order is preserved."""
        try:
            while not stop.is_set():
                fr = reader.read()
                if fr is None:
                    break
                last_activity[0] = time.time()
                op, payload = fr
                if op == 0x8:  # close
                    client_said_bye[0] = True
                    c2c.extend(ws._ws_close_frame())
                    _wake(wake_w)
                    break
                if op == 0x9:  # ping -> pong (echoed to client)
                    reply = _ping_reply(payload)
                    if reply is None:  # oversized control frame: protocol error
                        log.log("ws proxy: oversized ping; closing (1002)", peer=handler.client_address[0])
                        c2c.extend(ws._ws_close_frame(1002, b"control-too-big"))
                        _wake(wake_w)
                        break
                    if not c2c.extend(reply):
                        with _stats_lock:
                            _stats["slow_drops"] += 1
                        break
                    _wake(wake_w)
                    continue
                if op in (0x1, 0x2, 0x0) and payload:  # text/binary/continuation
                    with c2s_lock:
                        ok = c2s.extend(payload)
                    if not ok:
                        with _stats_lock:
                            _stats["dropped_bytes"] += len(payload)
                            _stats["slow_drops"] += 1
                        log.log(
                            "ws proxy: client buffer overflow; dropping slow client", peer=handler.client_address[0]
                        )
                        break
                    _wake(wake_w)
        except Exception:
            pass
        finally:
            stop.set()
            _wake(wake_w)  # let the pump observe stop without waiting for the tick

    # Input wakeup: the reader signals this when it buffers bytes so the
    # pump forwards them immediately instead of waiting for the tick
    # (#latency). The pair and the reader thread are created INSIDE the
    # guarded region below: an exception between creating them and the
    # proxy loop used to leak both descriptors on every failed connect.
    wake_r = wake_w = None
    t = None
    retries_left = config.VNC_RETRIES
    backoff = config.VNC_BACKOFF
    last_ping = [0.0, 0]  # [last ping sent, consecutive failed ping writes]
    try:
        wake_r, wake_w = socket.socketpair()
        wake_r.setblocking(False)
        wake_w.setblocking(False)
        t = threading.Thread(target=client_to_target, args=(wake_w,), daemon=True)
        t.start()
        while True:
            status = _pump(handler, target, c2s, c2c, c2s_lock, stop, last_activity, last_ping, wake_r)
            if status != "upstream" or stop.is_set():
                break
            # upstream lost while the client is still open -> reconnect (#39)
            try:
                target.close()
            except Exception:
                pass
            new_target = None
            attempt = 0
            while attempt < retries_left and not stop.is_set():
                with _stats_lock:
                    _stats["reconnects"] += 1
                log.log(
                    f"ws proxy: upstream lost, reconnecting in {backoff:.2f}s (attempt {attempt + 1}/{retries_left})"
                )
                time.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX)
                try:
                    # re-authenticate the new upstream connection too (#122)
                    new_target = _connect_authenticated(password)
                    break
                except VncAuthError as e:
                    log.log(f"ws proxy: reconnect auth failed (fail closed): {e}")
                    attempt = retries_left  # a wrong password will not fix itself
                    new_target = None
                    break
                except Exception as e:
                    log.log(f"ws proxy: reconnect attempt failed: {e}")
                    attempt += 1
            if new_target is None:
                # permanent failure: close the client with a clear message
                _send_to_client(handler, ws._ws_close_frame(1013, b"vnc-unavailable"))
                log.log("ws proxy: upstream permanently unavailable; closing client", peer=handler.client_address[0])
                break
            target = new_target
            last_activity[0] = time.time()
            # c2s keeps buffering meanwhile; order is preserved because the
            # pump is the only writer and flushes the buffer before reads.
    except Exception:
        pass
    finally:
        stop.set()
        if wake_w is not None:
            _wake(wake_w)
        try:
            target.close()
        except Exception:
            pass
        if t is not None:
            try:
                t.join(timeout=2)  # reader is done with the wake sockets after this
            except RuntimeError:
                pass  # setup failed before the thread was started
        for s in (wake_r, wake_w):
            if s is None:
                continue
            try:
                s.close()
            except OSError:
                pass
        with _stats_lock:
            _stats["active"] -= 1
            _stats["closed"] += 1
        with _live_lock:
            _live.discard(handler)
        limits.release("ws")
        if not client_said_bye[0]:
            # the peer vanished mid-press: release anything it left held, or
            # every later keystroke on that desktop arrives as a shortcut
            try:
                windows.release_modifiers()
            except Exception:
                pass
        log.log(f"ws proxy close {handler.client_address[0]}")


def shutdown_all():
    """Force-close every live client socket so proxy threads wake and exit
    during graceful shutdown (#25)."""
    with _live_lock:
        handlers = list(_live)
    for h in handlers:
        try:
            h.connection.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            h.connection.close()
        except Exception:
            pass
    return len(handlers)
