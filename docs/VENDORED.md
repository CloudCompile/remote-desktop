# Vendored code provenance (#20)

Recorded: 2026-11-13 (last vendor refresh). Regenerate the checksums with:

    find web/vendor web/core -type f | sort | xargs sha256sum > docs/VENDORED.sums

Only `web/core/` and `web/vendor/` are vendored. The rest of `web/` is
project code (MIT): `web/app/` is the custom shell, `web/include/` holds
project images, and `web/index.html`, `web/touch.js`, `web/login.*` are
ours. `remote_desktop/_vendor/qrcodegen.py` is vendored Python (see below).

## noVNC — `web/core/`

- **Upstream:** https://github.com/novnc/noVNC
- **License:** Mozilla Public License 2.0 (**MPL-2.0**), not Apache-2.0.
  Full text: [`LICENSES/MPL-2.0.txt`](../LICENSES/MPL-2.0.txt); the
  authoritative record is [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
- **Files:** the RFB client (`rfb.js`, `websock.js`), the display and
  decoder/input/util subtrees used by `web/index.html`.
- **Customised:** this copy is modified for the mobile shell (touch layer
  integration, reconnect behaviour). Do not hot-swap with an upstream
  release without diffing `web/touch.js` and the reconnect paths in
  `web/core/rfb.js`.
- **Provenance:** upstream noVNC v1.x tree, customized. Exact upstream
  commit lineage predates the vendoring snapshot and is not recorded here;
  updates replace the tree wholesale and must re-record `VENDORED.sums`.

## pako — `web/vendor/pako/`

- **Upstream:** https://github.com/nodeca/pako
- **License:** MIT (the zlib-derived inflate/deflate sources additionally
  carry the zlib licence in their headers)
- **Version:** 2.x line (see its own README.md); imports trimmed to the
  deflate/inflate paths noVNC uses.

## qrcodegen — `remote_desktop/_vendor/qrcodegen.py`

- **Upstream:** https://github.com/nayuki/QR-Code-generator (Python port)
- **License:** MIT
- **Use:** server-side SVG QR rendering for 2FA enrollment (`/api/2fa/qr`).
- Not part of `VENDORED.sums`, which covers only `web/vendor` and
  `web/core`.

## Integrity

`VENDORED.sums` holds the SHA-256 of every vendored file at the last
vendor refresh. CI re-verifies it with:

    sha256sum -c docs/VENDORED.sums

A change to a vendored file without a matching entry is either a local
customisation (must be documented above) or tampering.
