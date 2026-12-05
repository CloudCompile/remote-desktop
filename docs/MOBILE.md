# Mobile browser plan

Goal: a Linux desktop that feels native on a phone browser — not a
desktop shrunk into a viewport. This plan is ordered by measured impact
on perceived speed and battery, not by feature count.

## Constraints we accept

- **One network round trip is the floor.** Input → server → repaint →
  client costs ~1 RTT. Only a nearer server changes that; WebRTC was
  removed for this reason ([ADR-0008](adr/0008-remove-webrtc-transport.md)).
- **2 vCPUs, software encode.** Xtigervnc is the only encoder now
  (ADR-0008 removed the duplicate). Its CPU is the server-side ceiling.
- **TigerVNC 1.13, no continuous-update push in our probe.** The client
  still re-requests per frame unless the server's CU handshake completes.
- **1520×776 framebuffer.** It is a ~760×388 logical desktop at 2×
  density — do not "fix" it by shrinking, or text gets soft.

## What already exists (do not rebuild)

Trackpad **and** direct-touch modes, pinch zoom + pan, two/three-finger
gestures, edge-palm rejection, rAF-coalesced pointer sends, custom/sticky
keys, IME-aware soft keyboard, clipboard both ways, share target, PWA
install prompt, wake lock, orientation lock, auto-hiding toolbar,
safe-area/dvh layout, reconnect with backoff, RTT dot, four locales.

The gaps below are about *cost and lifecycle*, not gestures.

---

## Phase 0 — instrument the phone (S) · shipped in 2.6.16

Without numbers we will tune the wrong thing again.

- Add to the "More → Connection" box: framebuffer **updates/s**, **KB/s**,
  time since the last update, render-queue depth (`rfb._display.pending()`),
  and reconnect count (already there).
- Add `?diag=1` to pin a compact overlay over the canvas with the same
  numbers, so a real session can be watched without opening a sheet.

**Done when:** a scrolling session on the phone shows whether the limit
is RTT, server encode, or client decode.

## Phase 1 — lifecycle hygiene (S–M) · shipped in 2.6.16

The stream currently runs while the phone is in a pocket.

- **Pause when hidden.** On `visibilitychange` → hidden, suppress the
  reconnect loop immediately (the OS can freeze the tab before any timer
  fires) and stop the framebuffer after a short grace (~10 s) so a quick
  app switch costs nothing. Simplest reliable form: `rfb.disconnect()` and reconnect on
  `visible`; the sheet already survives reconnects. A lighter variant
  (stop requesting without dropping the socket) needs a noVNC patch and
  is only worth it if reconnects prove expensive.
- **Resume refresh.** On visible, reconnect if closed and request a full
  update; show the overlay immediately rather than a stale canvas.
- **Network events.** Listen for `online`/`offline` and
  `navigator.connection` `change`; on offline show "no network" instead
  of a spinning reconnect.
- **Half-open sockets.** noVNC's websocket can die silently after a
  lock. Send a websocket-level ping every ~15 s and force a reconnect
  after two missed pongs (the `/api/health` ping is a separate TCP
  connection and cannot detect this).
- **PWA polish.** Manifest `shortcuts` (Apps / Keyboard / Files),
  `display_override`, `launch_handler` and `id` are in. iOS
  `apple-touch-startup-image` splashes are deferred until there are
  device-sized art assets (a wrong-sized splash looks worse than none).

**Done when:** 30 minutes idle in a background tab costs ~0 bytes and a
resume paints within one RTT after reconnect; a dead socket is detected
in under 30 s.

## Phase 2 — adaptive quality (M) · shipped in 2.7.0

Quality is a manual 0–9 slider (default 6) and compression is fixed at
2. Make it react to the measured loop, while keeping the slider as a
manual override.

- Auto mode: step `qualityLevel`/`compressionLevel` (both are live
  pseudo-encodings, no reconnect) from an EWMA of frame latency and
  bytes/frame. Degrade fast (quality 6 → 4), recover slowly.
- Honor `navigator.connection.saveData` and `effectiveType` for the
  initial tier on cellular; never auto-upgrade above the manual value.
- Show the chosen tier in the More sheet ("Auto · q4/c6") so a bad
  picture is explainable.

**Done when:** a weak link settles at a lower tier within ~5 s instead
of visibly stuttering, and a good link returns to q6 without a reload.

## Phase 3 — geometry and legibility (M) · shipped in 2.7.0

The desktop size is whatever remote-resize last set; "fit" then scales
1.18 Mpix down to a phone.

- Size the remote desktop to the **visible canvas in CSS px × 2** (cap
  DPR at 2), not to device pixels and not to a hardcoded 1520×776.
- Remember geometry per device class (phone portrait / phone landscape /
  tablet / desktop) and apply it on connect when the user allows remote
  resize.
- Guard multi-client: a phone reconnect must not resize the desktop out
  from under a desktop viewer; show who owns the geometry.
- Keep 1:1 + pan as the "read detail" mode; never rely on downscaling.

**Done when:** a phone session is sharp at 100% zoom with ~3× fewer
pixels than today, and a second client does not fight over the size.

## Phase 4 — input polish (S, driven by Phase 0 data) · shipped in 2.7.0

Only after the measurements above:

- Drag-lock for long drags (file drags, window moves).
- Direct-mode two-finger scroll while a button is held.
- Sticky modifiers that survive the soft keyboard (Ctrl/Alt/Shift).
- Keyboard row spacing for one-handed use; check `visualViewport`
  behaviour on iOS 17+ with the sheet open.

## Phase 5 — server-side tuning (M, only with numbers) · shipped in 2.7.0

- Measured 24 vs 16 bpp: no gain (see Measurements). The session stays
  at 24 bpp; encode is not the ceiling.
- CU handshake confirmed at the protocol level; the client reports
  `push`/`pull`, and pull mode gets the bounded extra-request pipeline
  as a fallback (no `rfb.js` fork needed).
- `-FrameRate` / `-CompareFB` defaults left alone — the phone-side
  numbers do not point at the encoder.

## Non-goals

- Bringing WebRTC back without a self-hosted relay **and** input on the
  same transport.
- A native shell (Tauri/Capacitor) before the PWA numbers say the
  browser is the limit.
- Server-side video encoding of the desktop.

## Sequencing

All five phases shipped in 2.6.16 and 2.7.0. What is still open:

- Splash screens need real per-device art.
- Multi-client geometry is a *guard* (no resize when someone else is
  connected), not shared-layout negotiation.
- Direct-mode scrolling while dragging is best-effort; it needs a real
  phone with a file drag to confirm.

## Measurements

Scratch Xvnc at 800x600 on :2/:3, identical `ffplay testsrc` 30 fps
content, Tight q6/c2, a client requesting 30 updates/s for 10 s:

| Depth | Xvnc CPU (10 s) | Output |
|---|---|---|
| 24 bpp | 0.34 s | 259 KiB/s |
| 16 bpp | 0.35 s | 274 KiB/s |

16 bpp buys nothing here (slightly more bytes, same CPU), so the session
stays at 24 bpp. Encode was never the bottleneck for this workload —
which matches the phone-side finding that latency, not throughput, was
the problem.

Continuous updates: TigerVNC 1.13.1 announces `EndOfContinuousUpdates`
once the client declares both Fence and ContinuousUpdates, which noVNC
does. A raw RFB probe against `:1` measured a pushed `FramebufferUpdate`
39 ms after new damage appeared, with no request in flight — so the phone
is in push mode, not one-frame-per-RTT pull mode. The client shows
`Transport: push (continuous)` in More → Connection. If a deployment
reports `pull`, the extra-request pipeline (one request per completed
update, bounded at two in flight) keeps the frame rate from collapsing.
