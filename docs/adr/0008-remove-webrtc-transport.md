# ADR-0008: Remove the WebRTC transport

- Status: accepted (supersedes ADR-0007, re-confirms ADR-0006)
- Date: 2026-11-17
- Deciders: the deployment's operator

## Context

ADR-0007 added WebRTC as an opt-in video/audio path: aiortc captures
DISPLAY with x11grab, encodes H.264/VP8 in software, and the browser
plays it while the noVNC websocket keeps carrying input.

In practice it never won on this deployment:

- **Every configured TURN URL was TCP.** The free Metered relay
  (`turns:...:443?transport=tcp`, `turn:...:443?transport=tcp`,
  `turn:...:80?transport=tcp`) was the only working path, because the
  Azure VM's network security group drops inbound UDP. Media went
  through a shared, congested third-party hop.
- **Two software encoders on two vCPUs.** `_make_tracks()` spawns one
  x11grab capture and one encoder *per peer*, while Xtigervnc keeps
  encoding the identical screen — the client only hid the canvas, it
  never stopped the framebuffer stream.
- **Input still rode the websocket.** A perfect video track cannot
  reduce tap-to-photon latency when the pointer events still traverse
  the noVNC path, so the transport could not improve the property
  users actually feel.

Meanwhile the thing that *did* make the client feel slow was a proxy
defect, not a transport limit: the websocket pump only flushed client
input on a 0.5 s `select()` tick (fixed in 2.6.13), and the remaining
floor is a single network round trip.

## Decision

Remove the WebRTC transport entirely: `remote_desktop/webrtc.py`, the
`/api/webrtc/*` endpoints, the `RD_WEBRTC*` settings, the client video
overlay and its settings switch, and the TURN credentials from the
service environment. ADR-0006's no-go verdict stands for v2.x.

The research artifacts stay in the tree as history:
`docs/adr/ADR-0006-*`, `docs/adr/0007-*` (superseded),
`prototypes/webrtc-audio/`.

## Consequences

- One encoding pipeline (Xtigervnc) and one client path (noVNC), so all
  remaining tuning is measurable in one place.
- No optional `aiortc` install, no TURN credentials in the unit file,
  no dead endpoints in the capability table or the audit surface.
- Audio continues over the existing HTTP/Opus streaming path.
- If UDP to the host is opened and a relay is self-hosted, a media
  transport could return — but it must carry input too, or it will not
  change perceived latency.

## Revisit triggers

- A self-hosted coturn (or a host with a public UDP port) makes direct
  or relay media cheaper than the noVNC path measured end-to-end.
- The client decode or encode on the server becomes the measured
  bottleneck rather than the round trip.
- A phone-class client where tap-to-photon latency is the dominant
  complaint and the network round trip cannot be reduced further.
