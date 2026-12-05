# HTTP API

Base URL: `http://127.0.0.1:8090` (put HTTPS in front for remote access).

Auth: login sets an `HttpOnly` cookie `rd_session`. Every endpoint below
requires it **except** `/api/health`, `/api/ready`, `GET /login`,
`POST /api/login` and the passkey login ceremony
(`POST /api/webauthn/auth/options`, `POST /api/webauthn/auth/verify`).
JSON errors are `{"ok": false, "error": "..."}` with 4xx/5xx status.

## Capabilities (#112)

Every `/api` route declares a minimum role; a request whose role is lower
gets `403 {"ok":false,"error":"forbidden: your role does not allow this
action"}` and an audit record. Unmapped paths fail closed at **admin**.

| Role | Level | May |
|---|---|---|
| viewer | 1 | read state, own account, own session, own pins/clipboard |
| operator | 2 | everything above + drive the desktop, files, uploads, app launches |
| admin | 3 | everything above + app store installs, users, audit, backups, keys |

`GET /api/auth_check` returns the caller's role and capabilities, so a
client can hide what it may not do.

## CSRF (#116)

Every state-changing request (POST, DELETE) must send the session's
`X-CSRF-Token` (fetch it from `GET /api/csrf`, mirrored in the readable
`rd_csrf` cookie) **and** a same-origin `Origin`/`Sec-Fetch-Site`.
Requests without those headers (curl, tests) rely on the token alone.
Exempt: `POST /api/login` (no session yet), `POST /api/logout` (stale
session escape hatch) and `POST /share` (the OS share sheet cannot set
headers) — all three are still origin-checked.

A rejected CSRF request answers `403` with `X-CSRF-Required: 1` and
`Connection: close`.

## Public

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/health` | — | `{"ok":true,"time":<unix>}` liveness probe (dependency-free) |
| GET | `/api/ready` | — | Readiness (#40): 200/503 with per-dependency `{x,vnc,pulse,ffmpeg}` status (cached `RD_READY_CACHE` s) |
| GET | `/login` | — | Login page |
| POST | `/api/login` | `{"username","password","code"?}` | Sets `rd_session` + `rd_csrf`; `401` on failure, `401 {"needs_2fa":true}` when a code is required, `403` cross-origin, `429` when rate-limited (#115) |
| POST | `/api/logout` | — | Revokes the session server-side and clears the cookie (CSRF-exempt) |

## Session / display

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/auth_check` | — | `{ok,user,role,caps:{view,operate,admin},sessions:{current}}` (#112) |
| GET | `/api/windows` | — | `{ok,wm,display:{w,h},windows:[{id,class,name}]}` |
| GET | `/api/window/thumbnail` | `?hid=` | Single-frame JPEG of one window; `502` when the capture fails |
| POST | `/api/window/action` | `{"hid","action":"close\|minimize\|maximize\|restore\|move\|resize\|layout\|focus","x"?,"y"?,"w"?,"h"?,"slot"?}` | Window management (#60/#61); `400` with the reason when refused |
| POST | `/api/geometry` | `{"enabled":bool,"reset"?}` | Per-app geometry remembering toggle/reset (#76) |
| POST | `/api/fit` | — | Resize known app windows to the display |
| POST | `/api/resize` | `?w=&h=` | `xrandr --size` fallback (VNC SetDesktopSize is preferred by the UI); the size is persisted (#31) |
| GET | `/api/stats` | — | `{cpu_pct,load,cores,mem_used,mem_total,disk_used,disk_total,uptime_s,conns,ws,geometry}` |

## Apps

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/apps` | — | Installed apps `[{id,name,desc,cmd,terminal,categories,wmclass}]`; `ETag`/`If-None-Match` → 304 (#77) |
| POST | `/api/launch` | `{"id": "firefox.desktop"}` | Launch, or focus/restore an existing window; failures carry `rid` for the log lookup (#75) |
| POST | `/api/open/<name>` | — | Legacy shortcuts: `discord`, `chrome`, `firefox`, `nautilus`, `terminal` |
| POST | `/api/paste` | `{"text":"...","mode":"keys\|clipboard\|auto"?}` | Type (or paste) into the focused window; keys mode caps at 5000 chars and points at `mode:"clipboard"` instead (#74) |
| GET | `/api/custom-apps` | — | Custom app entries (#63) |
| POST | `/api/custom-apps` | `{"label","cmd":[...],"desc"?,"wmclass"?,"icon"?,"terminal"?,"id"?}` | Create or replace a custom entry; `cmd` is an argv vector — no shell wrappers |
| DELETE | `/api/custom-apps` | `?id=` | Remove one custom entry |
| POST | `/api/launches/clear` | — | Clear launch history (pins and apps are kept) (#62) |

## App store (Debian/Ubuntu)

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/store` | — | Curated catalog with `installed` flags |
| GET | `/api/store/search` | `?q=` | AppStream search, falls back to `apt-cache` |
| GET | `/api/store/status` | `?pkg=` | `{"installed":bool,"installing":bool}` |
| GET | `/api/store/backend` | — | Detected backend and its capabilities (#67) |
| GET | `/api/store/collections` | — | Curated collections with install status (#69) |
| POST | `/api/store/install` | `{"pkg": "vlc"}` | Starts `sudo apt-get install -y` in the background (admin) |
| POST | `/api/store/remove` | `{"pkg"}` | Uninstall (admin, audited) (#66) |
| POST | `/api/store/update` | `{"pkg"}` | Upgrade (admin) (#66) |
| POST | `/api/store/cancel` | `{"pkg"}` | Cancel the running job (#66) |
| POST | `/api/store/launch` | `{"name": "vlc"}` | Launch a catalog entry by name |

Package names are validated with the same rule on every route; invalid
names answer `400`.

## Pins

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/pins` | — | `{pins,folders,...}` snapshot, `"Unfiled"` is virtual (#64) |
| POST | `/api/pins/toggle` | `{"id": "...desktop"}` | Add/remove a pin, returns the new list |
| POST | `/api/pins/folder` | `{"name"}` | Create a folder (per-user, #64/#120) |
| DELETE | `/api/pins/folder` | `?name=` | Delete a folder; its pins fall back to Unfiled |
| POST | `/api/pins/assign` | `{"id","folder"}` | A pin lives in at most one folder |
| POST | `/api/pins/reorder` | `{"ids":[...]}` | Persist the new order |

## Settings

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/settings` | — | Opt-in toggles (#72/#76) |
| POST | `/api/settings` | `{"key","value":bool}` | Change one known boolean toggle; unknown key or non-boolean → `400` |

## Clipboard

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/clipboard` | — | `{"clipboard","primary","text"}` |
| POST | `/api/clipboard/set` | `{"text": "..."}` | Set the X clipboard (100 000 char cap) |
| GET | `/api/clipboard/history` | `?q=&tag=` | `{items:[{id,preview,source,ts,pinned,tags}],tags}` (#70, per-user #120) |
| GET | `/api/clipboard/sync` | `?since=&peek=1` | Desktop → phone push of new items after a cursor; `peek=1` returns only the cursor (#72) |
| GET | `/api/clipboard/item` | `?id=` | `{id,text}` of one history item |
| GET | `/api/clipboard/image` | `?id=` | PNG body of a stored clipboard image (#71) |
| POST | `/api/clipboard/paste` | `{"id": "..."}` | Put a history item (text or image) on the X clipboard |
| POST | `/api/clipboard/pin` | `{"id","pinned":bool}` | Pin/unpin an item (#70) |
| POST | `/api/clipboard/tag` | `{"id","tags":[...]}` | Replace an item's tags (#70) |
| POST | `/api/clipboard/remove` | `{"id": "..."}` | Delete one item |
| POST | `/api/clipboard/clear` | — | Clear history; pinned items are kept (#70) |

## Files & transfer

Shared roots (#84): `RD_FILES_ROOTS=/data/projects:Projects:ro,/srv/media:Media:quota=1073741824`
(default: single root from `RD_FILES_DIR`). Every path is relative to a root;
`root` is the root id (`r0`, `r1`, …) or its label (case-insensitive). All
operations are fd-contained (#91): symlinks and traversal payloads cannot
escape a root. Limits: 2 GB per file, 8 MiB per chunk (sessions), and the
`RD_FILES_RESERVE` free-space check (#89) refuses uploads that would cross it
(HTTP 507). Non-admin users only see their own private root unless
`RD_USERS_SHARED_ROOTS` exposes the configured roots (#120).

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/files` | `?root=&path=&sort=name\|size\|mtime\|type&dir=asc\|desc&dirs_first=0\|1` | Listing (#79/#81): `{ok, roots, root, root_label, readonly, path, entries:[{name,type,size,mtime,mode,owner,group}], dirs, files, disk:{free,total,used,reserve,quota,warn_pct}}` |
| GET | `/api/files/roots` | — | Roots + startup errors (#84; errors are admin-only) |
| GET | `/api/files/search` | `?root=&path=&q=&limit=` | Bounded recursive search (#81): `{matches:[entry+dir], scanned, truncated}` (caps: 4000 scanned / 200 results / 2 s) |
| GET | `/api/files/content` | `?root=&path=&inline=0\|1`, `Range`, `If-Range` | Ranged download (#83): 200/206, `Accept-Ranges`, `ETag`; malformed/multi/unsatisfiable ranges → 416 + `Content-Range: bytes */size`; `inline=1` serves safe MIME types only (#82 — SVG/HTML are never inline) |
| GET | `/api/files/thumb` | `?root=&path=&size=` | Thumbnail (#82): small raster images stream the original; PDF/video/large images go through host tools into an mtime+size-keyed cache; 415 unsafe/unknown type, 501 no tool on host |
| GET | `/api/files/audit` | `?limit=` | Audit records, newest last (admin, #92) |
| GET | `/api/files/transfers` | — | Transfer queue (#88): `{transfers:[{id,kind,name,path,size,offset,state,retries,pct}], aggregate}` |
| GET | `/api/files/upload/status` | `?session=` | One session's acknowledged offset (#78) |
| GET | `/api/download` | `?name=` | Legacy flat download (first root, `application/octet-stream`, now also range-capable) |
| POST | `/api/upload` | `?name=`, raw body | Legacy single-shot upload (atomic #15, 2 GB cap, reserve-checked #89) |
| POST | `/api/files/mkdir` | `{"root","path"}` | Create directory (and parents) |
| POST | `/api/files/rename` | `{"root","path","name"}` | Rename within its directory; NFC/case collisions → 409 (#86) |
| POST | `/api/files/move` | `{"root","paths":[],"dest","root2?","overwrite?"}` | Move (auto-renames on collision) |
| POST | `/api/files/copy` | `{"root","paths":[],"dest","root2?","overwrite?"}` | Copy (cross-root aware) |
| POST | `/api/files/delete` | `{"root","paths":[]}` (or legacy `{"name"}`) | Bulk delete; 200 all-deleted / 207 partial with per-item `failed` |
| POST | `/api/files/chmod` | `{"root","path","mode"}` | Octal mode; setuid/setgid → 403 (#90) |
| POST | `/api/files/archive` | `{"root","paths":[],"format":"zip\|tar.gz\|tar.xz","name"}` | Create archive (#85, `RD_ARCHIVE_CAP` cap) |
| POST | `/api/files/extract` | `{"root","path","dest"}` | Safe extraction (#85): zip-slip/symlink members refused or skipped, total size capped |
| POST | `/api/files/upload/init` | `{"root","path","name","size","sha256?","chunk_size?","session?"}` | Start or RESUME a session (#78) → `{session, offset, chunk_size, exists}`; resume returns the acknowledged offset |
| POST | `/api/files/upload/chunk` | `?session=&offset=`, raw body, `X-Chunk-Sha256` | One verified chunk; wrong checksum → 400 (offset unchanged, retry), paused → 409, wrong offset → 409 |
| POST | `/api/files/upload/complete` | `{"session"}` | Verify + atomic move into place; incomplete → 409, checksum → 400 |
| POST | `/api/files/upload/cancel` | `{"session"}` | Drop the session and its partial data |
| POST | `/api/files/transfers/pause` | `{"id"}` | Pause (acknowledged bytes kept) (#88) |
| POST | `/api/files/transfers/resume` | `{"id"}` | Resume |
| POST | `/api/files/transfers/cancel` | `{"id"}` | Cancel + clean partial data |
| POST | `/api/files/transfers/retry` | `{"id"}` | Retry from the acknowledged offset |
| POST | `/share` | multipart/form-data (`files`) | PWA share-target upload (#87): saves each part into the chosen root, 303 → `/` |

File-error responses are JSON `{"ok": false, "error": "<client-safe>"}` with
400 (invalid), 403 (read-only root, symlink, setuid), 404 (missing),
409 (exists / paused / incomplete / collision), 413 (too large),
503 (session cap), 507 (reserve/quota exceeded). Every mutating operation
writes one audit record (#92): `ts, action, user, ip, rid, root, path, dest,
size, result` — never file contents.

See [FILES.md](FILES.md) for the containment model, storage layout, quotas
and backup guidance.

## Backup / state (#30)

| Method | Path | Description |
|---|---|---|
| POST | `/api/backup` | Snapshot pins + clipboard history into the versioned backups dir (admin) |
| GET | `/api/backup` | List backups with their manifests (admin) |

Backups live in `RD_STATE_DIR/backups/` (newest 5 kept). CLI:
`control.py --export-state FILE.tar.gz` / `--import-state FILE.tar.gz`
move state between hosts; the password hash is never included.

## Account & security

Self-service routes work for every role; they always act on the calling
user, never on a username from the request body.

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/csrf` | — | `{ok,token}` for this session; also sets the readable `rd_csrf` cookie (#116) |
| GET | `/api/account` | — | `{user,role,created,last_login,totp:{enabled,required},recovery_codes_left,passkeys,notify:{enabled,failed_24h},failed_24h}` (#109/#118/#123) |
| POST | `/api/account/password` | `{"current","new","keep_sessions"?}` | Rotate the password; the signing key is rotated and every other session revoked unless `keep_sessions` is true (#118) |
| GET | `/api/sessions` | — | Device list without tokens: `[{id,user,label,ip,created,last_seen,current}]` (#114) |
| POST | `/api/sessions/revoke` | `{"id"}` | Revoke one of your sessions by its 12-char public id; `404` when unknown (#114) |
| POST | `/api/sessions/revoke-all` | — | Revoke every session of yours except this device (#114) |
| GET | `/api/2fa` | — | `{enabled,recovery_left,required}` (#109) |
| GET | `/api/2fa/qr` | — | SVG QR of the pending `otpauth://` URI; `404` when nothing is staged, `501` when no QR renderer is available |
| POST | `/api/2fa/setup` | `{"password"}` | Stage a new TOTP secret after re-entering the current password (step-up); returns `{secret,uri}` |
| POST | `/api/2fa/enable` | `{"code","password"}` | Activate the staged secret after step-up; returns one-time `{recovery_codes}` |
| POST | `/api/2fa/disable` | `{"password","code"?}` | Requires the password and, when enrolled, the current code |
| POST | `/api/2fa/recovery/regenerate` | `{"code"}` | Fresh recovery codes; the old ones stop working |
| GET | `/api/notify` | — | Unread login alerts + known devices (marks them seen) (#123) |
| POST | `/api/notify/test` | — | Queue a test notification (#123) |

## Admin

Admin routes are audited (#113) and act on other accounts.

| Method | Path | Body / query | Description |
|---|---|---|---|
| GET | `/api/admin/users` | — | Account list without hashes (#111) |
| DELETE | `/api/admin/users` | `?username=` | Delete an account and revoke its sessions |
| POST | `/api/admin/user` | `{"action":"create\|role\|status\|password\|delete","username","password"?,"role"?,"status"?}` | Account management; a role change, a disable and a password reset revoke that user's sessions (#111/#114) |
| GET | `/api/admin/audit` | `?kind=&q=&limit=` | Audit records, filterable, limit 1-1000 (#113) |
| GET | `/api/admin/audit/verify` | — | `{chain_ok,first_bad,checked}` — tamper-evident chain check (#113) |
| GET | `/api/admin/keys` | — | `{key_version}` of the session-signing key (#118) |
| POST | `/api/admin/keys/rotate` | `{"keep_sessions"?}` | Rotate the signing key; other sessions are revoked unless `keep_sessions` is true (#118) |

## Passkeys (WebAuthn, #110)

Behind `RD_WEBAUTHN=1` plus the optional `webauthn` package; otherwise
these answer `403` with the setup hint. The login ceremony is public and
origin-checked; registration and removal need a session.

| Method | Path | Body / query | Description |
|---|---|---|---|
| POST | `/api/webauthn/auth/options` | — | PublicKeyCredentialRequestOptions for login |
| POST | `/api/webauthn/auth/verify` | assertion JSON | Verifies the assertion, then mints a session exactly like a password login; `401` on failure |
| POST | `/api/webauthn/register/options` | — | PublicKeyCredentialCreationOptions for the calling user |
| POST | `/api/webauthn/register/verify` | attestation JSON | Finish registration |
| DELETE | `/api/webauthn/credentials` | `?id=` | Remove one passkey; `{removed}` |

## Audio

The capture pipeline picks a PulseAudio sink (user selection or default,
falling back safely when a selected sink disappears, #94), encodes once
per quality tier and fans chunks out to every listener (#105).

| Method | Path | Description |
|---|---|---|
| GET | `/api/audio/status` | PulseAudio/sink status + ffmpeg log tail |
| GET | `/api/audio/sinks` | Sinks with name, description, state, volume, mute; the selected sink and any fallback notice (#94) |
| POST | `/api/audio/sink` | `{"name"}` — point the capture pipeline at this sink (#94) |
| POST | `/api/audio/volume` | `{"sink"?, "volume"?, "mute"?}` — percent 0-150 (clamped) and mute; persisted and re-applied at startup so they survive reconnects (#94) |
| GET | `/api/audio/apps` | Playing applications grouped by name with per-stream levels and stored defaults (#95) |
| POST | `/api/audio/app-volume` | `{"app", "volume"?, "mute"?}` — every live stream of one app; the level becomes that app's default for new streams (#95) |
| GET | `/api/audio.opus` | Live Opus/WebM stream; `?bitrate=` (16000-320000, clamped) picks the tier, `?shared=0` forces an isolated per-client capture (#96/#105) |
| GET | `/api/audio.raw` | Live PCM s16le 44.1 kHz stereo stream |
| GET | `/api/audio/test` | Plays a 4 s 440 Hz test tone into the sink (works without a running audio session) |
| GET | `/api/audio/diagnostics` | Sink, source, codec, bitrate, captures, listeners, recording state, last error, notice, log tail (#106) |
| GET | `/api/audio/record` | Recording status: active, name, seconds, bytes, caps (#102) |
| POST | `/api/audio/record` | `{"action": "start"\|"stop", "format"?: "opus"\|"flac", name?}` — desktop-audio recording into the files root (#102) |
| GET | `/api/audio/recordings` | Stored recordings with download paths (#102) |
| GET | `/api/media/status` | MPRIS players (via `playerctl`), when available (#101) |
| POST | `/api/media/keys` | `{"key"}` — one of play/pause/playpause/next/prev/stop/mute/volup/voldown; MPRIS when possible, XF86 keysyms otherwise (#101) |

Quality presets (#96): `low` = 48 kbps (complexity 3), `medium` = 96 kbps
(complexity 6), `high` = 160 kbps (complexity 9); a custom `bitrate` is
clamped server-side. The client switches tiers without a page reload and
falls back automatically on constrained links.

Recording (#102) writes WebM/Opus (or FLAC) in small self-contained
clusters under `Recordings/` in the first shared files root: a crash
loses at most the last cluster. A watchdog enforces `RD_REC_MAX_MINUTES`
and `RD_REC_MAX_MB`; SIGTERM finalizes the file cleanly.

## Devices in (desktop browser clients)

The web UI shows these controls only on desktop browsers; the endpoints
accept any authenticated client. Mic in creates a `remote_mic` PulseAudio
source (a null sink `remote_mic_sink` remapped into a capture source),
fed with s16le / 48 kHz / mono PCM from websocket binary frames via
ffmpeg. Cam in needs the `v4l2loopback` module on the desktop and decodes
WebM (MediaRecorder) frames onto the first `/dev/video*` device — set
`REMOTE_CAM_DEVICE` to pick a specific one.

| Method | Path | Description |
|---|---|---|
| GET | `/api/mic` | WebSocket (operator); binary frames = raw s16le 48 kHz mono PCM |
| GET | `/api/mic/status` | Virtual mic source status |
| GET | `/api/camera` | WebSocket (operator); binary frames = WebM video chunks |
| GET | `/api/camera/status` | v4l2loopback/device status; 409 if already in use |

## Desktop transport & icons

The desktop is [noVNC](https://github.com/novnc/noVNC) talking RFB through
the `/websockify` bridge. There is no WebRTC transport: it was evaluated
and removed in 2.7.4 (see [ROADMAP.md](../ROADMAP.md)).

| Method | Path | Description |
|---|---|---|
| GET | `/api/vnc/clients` | Active websocket proxies, one per connected tab: `{count,clients:[{index}]}` (data-minimised: never another client's address) — used by the geometry guard so a reconnect cannot resize the desktop under another viewer (Phase 3, [MOBILE.md](MOBILE.md)) |
| GET | `/icon/<app-id>` | Resolved `.desktop` icon (PNG/SVG/JPEG), cache 1 day; only icons the app registry discovered can be served (`404` otherwise) |
| GET | `/websockify` | RFB over WebSocket, proxied to `VNC_HOST:VNC_PORT` (operator capability) |

## Example

```sh
curl -c jar -X POST localhost:8090/api/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"secret"}'
# state-changing calls need the session's CSRF token
csrf=$(curl -b jar localhost:8090/api/csrf | jq -r .token)
curl -b jar -X POST localhost:8090/api/clipboard/set \
  -H "X-CSRF-Token: $csrf" -H 'Content-Type: application/json' \
  -d '{"text":"hello"}'
curl -b jar localhost:8090/api/apps | jq '.apps[0]'
```
