"""Regression tests for the data-integrity audit findings (files/state/users).

Covers:
- upload sessions are bound to their owner and to the root they started in
- the declared (and undeclared) upload size is charged to the root quota
- the used-bytes cache no longer hides freshly written bytes from the quota
- share-target uploads refuse an oversize body before reading it
- state persistence failures are loud and reported, never silent
- a corrupt users store fails CLOSED (no legacy-admin fallback, never overwritten)
- a disabled account cannot authenticate
"""

import io
from pathlib import Path

import pytest

from remote_desktop import config, files as rd_files, state as rd_state, users as rd_users


@pytest.fixture(autouse=True)
def clean_globals(tmp_path, monkeypatch):
    """Keep the module globals (roots, sessions dir, caches, store) isolated."""
    saved = {
        "roots": list(rd_files.ROOTS),
        "errors": list(rd_files.ROOT_ERRORS),
        "base": rd_files.STATE_BASE,
        "reserved": dict(rd_files._reserved),
        "disk": dict(rd_files._disk_cache),
    }
    rd_files.ROOTS[:] = []
    rd_files.ROOT_ERRORS[:] = []
    rd_files.STATE_BASE = str(tmp_path / "files-state")
    rd_files._reserved.clear()
    rd_files._disk_cache.clear()
    rd_users.invalidate()
    monkeypatch.setattr(rd_users, "users_dir", lambda: str(tmp_path / "users"))
    yield
    rd_files.ROOTS[:] = saved["roots"]
    rd_files.ROOT_ERRORS[:] = saved["errors"]
    rd_files.STATE_BASE = saved["base"]
    rd_files._reserved.clear()
    rd_files._reserved.update(saved["reserved"])
    rd_files._disk_cache.clear()
    rd_files._disk_cache.update(saved["disk"])
    rd_users.invalidate()


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "downloads"
    d.mkdir()
    r = rd_files.Root("r0", str(d), "Downloads")
    rd_files.ROOTS[:] = [r]
    return r


def _quota_root(tmp_path, quota, rid="q0"):
    d = tmp_path / rid
    d.mkdir()
    r = rd_files.Root(rid, str(d), "Q", quota=quota)
    rd_files.ROOTS[:] = [r]
    return r


# ---------------------------------------------------------------- upload ownership


def test_upload_session_is_bound_to_its_owner(root):
    sid = rd_files.upload_init(root, "", "a.bin", size=4, user="alice", cap=3)["session"]
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.upload_complete(sid, user="bob")
    assert err.value.status == 404
    with pytest.raises(rd_files.FilesError):
        rd_files.upload_chunk(sid, 0, b"abcd", user="bob")
    with pytest.raises(rd_files.FilesError):
        rd_files.upload_status(sid, user="bob")
    with pytest.raises(rd_files.FilesError):
        rd_files.upload_cancel(sid, user="bob")

    rd_files.upload_chunk(sid, 0, b"abcd", user="alice")
    done = rd_files.upload_complete(sid, user="alice")
    assert done["name"] == "a.bin"
    assert (Path(root.path) / "a.bin").read_bytes() == b"abcd"


def test_personal_root_upload_completes_for_its_owner(tmp_path):
    """The old code resolved the stored rid with no user, so a non-admin's
    personal upload could never complete (and a rid guess could resolve to
    another root). The owner is derived from the server-resolved root."""
    files_dir = tmp_path / "users" / "alice" / "files"
    files_dir.mkdir(parents=True)
    rd_files.ROOTS[:] = []
    r = rd_files.personal_root("alice")
    assert r.rid == "u0"

    sid = rd_files.upload_init(r, "", "selfie.bin", size=3, user="alice")["session"]
    rd_files.upload_chunk(sid, 0, b"abc", user="alice")
    # server.py-style call without an explicit user still lands in alice's root
    done = rd_files.upload_complete(sid)
    assert done["root"] == "u0"
    assert (files_dir / "selfie.bin").read_bytes() == b"abc"


def test_upload_refuses_when_the_root_moved(root, tmp_path):
    sid = rd_files.upload_init(root, "", "t.bin", size=4)["session"]
    sdir, meta = rd_files._session_load(sid)
    meta["root_path"] = str(tmp_path / "elsewhere")
    rd_files._session_write_meta(sdir, meta)
    rd_files.upload_chunk(sid, 0, b"abcd")
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.upload_complete(sid)
    assert err.value.status == 409


def test_transfers_are_scoped_per_user(root):
    rd_files.upload_init(root, "", "a.bin", size=10, user="alice", cap=3)
    rd_files.upload_init(root, "", "b.bin", size=10, user="bob", cap=3)
    alice = [j["name"] for j in rd_files.transfers_snapshot(user="alice", cap=1)["transfers"]]
    assert alice == ["a.bin"]
    admin = {j["name"] for j in rd_files.transfers_snapshot(user="admin", cap=3)["transfers"]}
    assert admin == {"a.bin", "b.bin"}
    assert len(rd_files.active_sessions(user="alice", cap=1)) == 1
    assert len(rd_files.active_sessions(user="admin", cap=3)) == 2


# ---------------------------------------------------------------- quota accounting


def test_quota_reservations_block_concurrent_uploads(tmp_path):
    r = _quota_root(tmp_path, 100)
    sid = rd_files.upload_init(r, "", "a.bin", size=60)["session"]
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.upload_init(r, "", "b.bin", size=60)
    assert err.value.status == 507
    rd_files.upload_cancel(sid)  # releases the promise
    assert rd_files.upload_init(r, "", "b.bin", size=60)["session"]


def test_chunks_beyond_the_declared_size_are_quota_checked(tmp_path):
    r = _quota_root(tmp_path, 100, rid="q1")
    sid = rd_files.upload_init(r, "", "g.bin", size=0)["session"]
    rd_files.upload_chunk(sid, 0, b"x" * 60)
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.upload_chunk(sid, 60, b"y" * 60)
    assert err.value.status == 507


def test_completed_upload_is_counted_by_the_next_quota_check(tmp_path):
    """The 60s used-bytes cache used to answer 0 for a root that had just
    received a file, so the next upload passed a quota it should fail."""
    r = _quota_root(tmp_path, 100, rid="q2")
    sid = rd_files.upload_init(r, "", "a.bin", size=40)["session"]  # caches used=0
    rd_files.upload_chunk(sid, 0, b"z" * 40)
    rd_files.upload_complete(sid)
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.quota_check(r, 80)
    assert err.value.status == 507


# ---------------------------------------------------------------- share target caps


class _ExplodingStream:
    def read(self, *a):
        raise AssertionError("the body must not be read for a refused upload")

    def readline(self, *a):
        raise AssertionError("the body must not be read for a refused upload")


def test_share_upload_rejects_oversize_body_before_reading(root):
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.share_target_save(root, _ExplodingStream(), rd_files.UPLOAD_LIMIT + 1, b"b")
    assert err.value.status == 413


def test_share_upload_requires_content_length(root):
    with pytest.raises(rd_files.FilesError) as err:
        rd_files.share_target_save(root, _ExplodingStream(), 0, b"b")
    assert err.value.status == 411


def test_share_upload_still_saves_a_part(root):
    body = b'--b\r\nContent-Disposition: form-data; name="f"; filename="hit.txt"\r\n\r\nhello\r\n--b--\r\n'
    saved = rd_files.share_target_save(root, io.BytesIO(body), len(body), b"b")
    assert saved == [{"name": "hit.txt", "size": 5}]
    assert (Path(root.path) / "hit.txt").read_bytes() == b"hello"


# ---------------------------------------------------------------- state persistence


def test_atomic_json_failure_is_loud_and_reported(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(rd_state.log, "log", lambda msg, **kw: calls.append(msg))
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory")
    assert rd_state._atomic_json(str(blocker / "state.json"), {"a": 1}) is False
    assert calls and "FAILED to persist" in calls[0]
    assert "state.json" in (rd_state.last_write_error() or "")


def test_save_pins_reports_a_failed_write(tmp_path, monkeypatch):
    monkeypatch.setattr(rd_state, "PINS_FILE", str(tmp_path / "pinsdir" / ".pins.json"))
    (tmp_path / "pinsdir").write_text("blocked")  # the parent "directory" is a file
    assert rd_state.save_pins(["app:1"]) is False


# ---------------------------------------------------------------- users store


def test_corrupt_store_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASS_FILE", str(tmp_path / "nopass"))
    path = tmp_path / "users" / "users.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"version": 1, "users": {"admin": ')
    rd_users.invalidate()

    assert rd_users.store_exists() is True
    assert rd_users.store_error()  # the failure is visible to operators
    assert rd_users.exists(config.AUTH_USER) is False
    assert rd_users.record(config.AUTH_USER) is None
    assert rd_users.is_default_admin_configured() is False
    assert rd_users.verify_password(config.AUTH_USER, "hunter2") is False
    assert rd_users.list_public() == []

    before = path.read_bytes()
    ok, err = rd_users.create("bob", "longenough1")
    assert ok is False and "unreadable" in err
    assert path.read_bytes() == before  # the only copy of the accounts is untouched
    assert rd_users.migrate_single_user() is False
    assert path.read_bytes() == before


def test_missing_store_keeps_the_legacy_admin(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASS_FILE", str(tmp_path / "nopass"))
    rd_users.invalidate()
    assert rd_users.store_exists() is False
    assert rd_users.store_error() is None
    assert rd_users.exists(config.AUTH_USER) is True
    rec = rd_users.record(config.AUTH_USER)
    assert rec and rec["legacy"] is True
    assert rd_users.migrate_single_user() is False


def test_disabled_account_cannot_verify(tmp_path):
    ok, err = rd_users.create("bob", "longenough1")
    assert ok, err
    assert rd_users.verify_password("bob", "longenough1") is True
    assert rd_users.set_status("bob", "disabled")[0] is True
    assert rd_users.is_active("bob") is False
    assert rd_users.verify_password("bob", "longenough1") is False
