"""Regression tests for two audit findings (v2.7.4):

1. `GET /icon/<id>` served any file the server could read: a custom app
   registered with `icon: "/etc/passwd"` (custom apps are CAP_OPERATE) made
   `apps.icon_path_for_app()` return that path. Icons must be contained in
   an icon root, and the id must never be treated as a path.

2. `auth.SECRET` was `sha256(PASS_HASH + "rd-secret-v2")`, so reading
   `.passhash` (through finding 1) was enough to forge an admin cookie.
   The signing key is now random and file-backed, never derived from a
   credential.
"""

import base64
import hashlib
import hmac
import os
import time

import pytest

from remote_desktop import apps, auth


# --------------------------------------------------------------- /icon containment


@pytest.fixture
def icon_root(tmp_path, monkeypatch):
    root = tmp_path / "icons"
    (root / "hicolor" / "128x128" / "apps").mkdir(parents=True)
    monkeypatch.setattr(apps, "ICON_ROOTS", (str(root),))
    return root


def test_icon_ids_are_never_paths(icon_root):
    for evil in (
        "..",
        ".",
        "../etc/passwd",
        "../../etc/passwd",
        "....//etc/passwd",
        "/etc/passwd",
        "etc/passwd",
        "..%2f..%2fetc%2fpasswd",
        "a/../../etc/passwd",
        "..\\..\\etc\\passwd",
        "passwd\x00.png",
        "x" * 200,
        "",
        None,
    ):
        assert apps.icon_path_for_app(evil) is None, evil


def test_custom_app_icon_outside_icon_roots_is_refused(icon_root, monkeypatch):
    monkeypatch.setattr(apps, "list_custom_apps", lambda: [{"id": "evil-1", "icon": "/etc/passwd"}])
    assert apps.icon_path_for_app("evil-1") is None


def test_custom_app_icon_inside_icon_root_is_served(icon_root, monkeypatch):
    served = icon_root / "hicolor" / "128x128" / "apps" / "mine.png"
    served.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(apps, "list_custom_apps", lambda: [{"id": "mine-1", "icon": str(served)}])
    assert apps.icon_path_for_app("mine-1") == os.path.realpath(served)


def test_symlink_escaping_the_icon_root_is_refused(icon_root, monkeypatch):
    link = icon_root / "hicolor" / "128x128" / "apps" / "link.png"
    try:
        link.symlink_to("/etc/passwd")
    except OSError:  # pragma: no cover - platform without symlink support
        pytest.skip("symlinks unavailable")
    monkeypatch.setattr(apps, "list_custom_apps", lambda: [{"id": "link-1", "icon": str(link)}])
    assert apps.icon_path_for_app("link-1") is None


def test_theme_icon_name_still_resolves(icon_root, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    png = tmp_path / ".local" / "share" / "icons" / "hicolor" / "128x128" / "apps" / "demo.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(apps, "ICON_ROOTS", (str(tmp_path / ".local" / "share" / "icons"),))
    assert apps.find_icon("demo") == os.path.realpath(png)
    monkeypatch.setattr(apps, "list_custom_apps", lambda: [{"id": "demo-1", "icon": "demo"}])
    assert apps.icon_path_for_app("demo-1") == os.path.realpath(png)


def test_desktop_entry_icon_resolves_but_absolute_escape_does_not(icon_root, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    png = tmp_path / ".local" / "share" / "icons" / "hicolor" / "128x128" / "apps" / "demo.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(apps, "ICON_ROOTS", (str(tmp_path / ".local" / "share" / "icons"),))
    d = tmp_path / "applications"
    d.mkdir()
    (d / "demo.desktop").write_text("[Desktop Entry]\nName=Demo\nExec=demo\nIcon=demo\n")
    (d / "evil.desktop").write_text("[Desktop Entry]\nName=Evil\nExec=true\nIcon=/etc/passwd\n")
    (d / "dir.desktop").write_text("[Desktop Entry]\nName=Dir\nExec=true\nIcon=/etc\n")
    monkeypatch.setattr(apps, "APP_DIRS", [str(d)])
    assert apps.icon_path_for_app("demo.desktop") == os.path.realpath(png)
    assert apps.icon_path_for_app("evil.desktop") is None
    assert apps.icon_path_for_app("dir.desktop") is None


# --------------------------------------------------------------- signing key


def test_signing_key_is_not_derived_from_the_password_hash():
    derived = hashlib.sha256((auth.PASS_HASH + "rd-secret-v2").encode()).digest()
    assert auth.SECRET != derived
    assert len(auth.SECRET) == 32


def test_token_forged_from_passhash_is_rejected(monkeypatch):
    # the pre-fix attack: attacker knows/reads .passhash and mints an admin cookie
    monkeypatch.setattr(auth, "PASS_HASH", "$6$rounds=1000$salt$" + "a" * 86)
    derived = hashlib.sha256((auth.PASS_HASH + "rd-secret-v2").encode()).digest()
    exp = int(time.time()) + 3600
    payload = f"{auth.AUTH_USER}:{exp}".encode()
    sig = hmac.new(derived, payload, hashlib.sha256).hexdigest()
    forged = base64.urlsafe_b64encode(payload + b":" + sig.encode()).decode()
    assert auth._verify_token(forged) is False
    # the server's own token still verifies (PASS_HASH makes legacy auth possible)
    assert auth._verify_token(auth._make_token(auth.AUTH_USER)) is True


def test_secret_file_is_created_once_private_and_reused(tmp_path, monkeypatch):
    path = tmp_path / "state" / "secret.key"
    monkeypatch.setattr(auth, "SECRET_FILE", str(path))
    first = auth._load_secret()
    assert path.is_file()
    assert len(first) == 32
    assert (path.stat().st_mode & 0o777) == 0o600
    assert auth._load_secret() == first  # a restart loads the same key
    assert auth._create_secret() == first  # another process adopts, never overwrites


def test_corrupt_secret_file_is_replaced(tmp_path, monkeypatch):
    path = tmp_path / "secret.key"
    path.write_bytes(b"short")
    monkeypatch.setattr(auth, "SECRET_FILE", str(path))
    key = auth._load_secret()
    assert len(key) == 32
    assert auth._read_secret(str(path)) == key  # usable for the next start


def test_unwritable_state_dir_falls_back_to_ephemeral_key_not_the_hash(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setattr(auth, "SECRET_FILE", str(blocker / "secret.key"))
    key = auth._load_secret()
    assert len(key) == 32
    assert key != hashlib.sha256((auth.PASS_HASH + "rd-secret-v2").encode()).digest()


def test_rotation_persists_and_keeps_the_old_key_in_grace(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "SECRET_FILE", str(tmp_path / "secret.key"))
    monkeypatch.setattr(auth, "KEYS_FILE", str(tmp_path / "keys.json"))
    monkeypatch.setattr(auth, "_keys_extra", None)
    monkeypatch.setattr(auth, "SECRET", b"a" * 32)
    old = auth.SECRET
    version = auth.rotate_key("test", grace=60, revoke_all=False)
    assert version == 2
    assert auth.SECRET != old and len(auth.SECRET) == 32
    assert auth._read_secret(str(tmp_path / "secret.key")) == auth.SECRET  # survives restart
    assert any(k["secret"] == old for k in auth._key_list())  # grace window (#118)


def test_reload_no_longer_rekeys_from_the_password(tmp_path, monkeypatch):
    passfile = tmp_path / "passhash"
    passfile.write_text("$6$rounds=1000$newsalt$" + "b" * 86)
    monkeypatch.setattr(auth, "PASS_FILE", str(passfile))
    before = auth.SECRET
    assert auth.reload() is True
    assert auth.SECRET == before
