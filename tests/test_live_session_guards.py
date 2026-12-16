"""Guards that keep a test from touching a live session (#live-clipboard,
#stuck-modifier)."""

import json
import os

import pytest

from remote_desktop import clipboard, config, windows


@pytest.fixture()
def marker(tmp_path, monkeypatch):
    path = tmp_path / "live-session.json"
    monkeypatch.setattr(config, "live_marker_path", lambda *a, **k: str(path))
    monkeypatch.setattr(config, "DISPLAY", ":1")
    monkeypatch.setattr(config, "ALLOW_LIVE_CLIPBOARD", False)
    path.write_text(json.dumps({"display": ":1", "pid": 424242, "port": 8090}))
    return path


def test_writing_onto_another_processes_display_is_refused(marker, monkeypatch):
    """A test that resolves to the live display must not write a selection."""
    spawned = []
    monkeypatch.setattr(clipboard.subprocess, "Popen", lambda *a, **k: spawned.append(a) or object())
    assert clipboard.live_display_in_use() is True
    assert clipboard._clip_set("clipboard", "probe") is False
    assert spawned == []  # xclip was never started


def test_the_server_itself_may_write(marker):
    marker.write_text(json.dumps({"display": ":1", "pid": os.getpid()}))
    assert clipboard.live_display_in_use() is False


def test_a_different_display_is_allowed(marker, monkeypatch):
    monkeypatch.setattr(config, "DISPLAY", ":9")
    assert clipboard.live_display_in_use() is False


def test_explicit_override(marker, monkeypatch):
    """RD_ALLOW_LIVE_CLIPBOARD=1 is the one way to mean it."""
    monkeypatch.setattr(config, "ALLOW_LIVE_CLIPBOARD", True)
    assert clipboard.live_display_in_use() is False


def test_missing_marker_is_not_a_lockout(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "live_marker_path", lambda *a, **k: str(tmp_path / "absent.json"))
    assert clipboard.live_display_in_use() is False


def test_image_paste_is_refused_too(marker, monkeypatch):
    monkeypatch.setattr(clipboard, "clip_image_path", lambda _id: "/tmp/x.png")
    res = clipboard.clipboard_set_image({"id": "abc"})
    assert res["ok"] is False and "live session" in res["error"]


def test_release_modifiers_sends_keyups(monkeypatch):
    calls = []
    monkeypatch.setattr(windows.procs, "_run", lambda cmd, **kw: calls.append(cmd) or (0, "", ""))
    assert windows.release_modifiers() is True
    assert calls and calls[0][:2] == ["xdotool", "keyup"]
    for name in ("Super_L", "Control_L", "Alt_L", "Shift_L"):
        assert name in calls[0]
