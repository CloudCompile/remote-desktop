# Architecture Decision Records

Short records of the decisions that shape this project. Each ADR states
the context, the decision, the consequences and what would make us revisit
it. Copy `template.md` to add a new one; numbers are sequential and never
reused.

| ADR | Decision | Status |
|---|---|---|
| [ADR-0001](ADR-0001-single-process-one-port.md) | Single process, one port | Accepted |
| [ADR-0002](ADR-0002-stdlib-only.md) | Stdlib-only server runtime | Accepted |
| [ADR-0003](ADR-0003-websocket-tcp-proxy-for-vnc.md) | WebSocket→TCP proxy for VNC | Accepted |
| [ADR-0004](ADR-0004-vendored-novnc-client.md) | Vendored noVNC client | Accepted |
| [ADR-0005](ADR-0005-file-backed-state.md) | File-backed runtime state | Accepted |
| [ADR-0006](ADR-0006-webrtc-media-transport.md) | WebRTC as the media transport: no-go for v2.x (#104) | Accepted |
| [ADR-0007](0007-webrtc-transport.md) | WebRTC transport via aiortc (opt-in, #137) | Superseded by ADR-0008 |
| [ADR-0008](0008-remove-webrtc-transport.md) | Remove the WebRTC transport | Accepted |
| [ADR-0009](0009-desktop-shell.md) | A separate desktop shell next to the phone shell | Accepted |
