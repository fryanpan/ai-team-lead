"""A peer whose board is served from another host gets that host in its launch env.

Without FEEDBACK_BASE_URL and the two access values, a session keeps talking to
the local server and loses its board when the board moves. Half the values is
worse than none: the peer comes up looking healthy and cannot write.
"""
import importlib.util
import os

import pytest

_spec = importlib.util.spec_from_file_location(
    "respawn", os.path.join(os.path.dirname(__file__), "..", ".claude",
                            "skills", "respawn-sessions", "respawn.py"))
respawn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(respawn)


def _registry(tmp_path, monkeypatch, extra):
    proj = tmp_path / "proj"
    proj.mkdir()
    reg = tmp_path / "registry.yaml"
    reg.write_text("projects:\n  peer:\n    path: " + str(proj) + "\n" + extra)
    monkeypatch.setattr(respawn, "REGISTRY_PATH", str(reg))
    monkeypatch.setattr(respawn, "_BOARD_ENV_CACHE", {})
    monkeypatch.setattr(respawn, "keychain_item_exists", lambda s: True)
    return str(proj)


FULL = ("    board_base_url: https://board.example.test\n"
        "    board_access_secret_service: secret-item\n"
        "    board_access_client_id_item: client-item   # read at spawn\n")


def test_no_board_fields_adds_nothing(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, "")
    assert respawn.remote_board_env(proj) == []


def test_full_set_passes_all_three(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    seen = []
    monkeypatch.setattr(respawn, "keychain_value",
                        lambda s: seen.append(s) or "cid-123")
    env = respawn.remote_board_env(proj)
    assert seen == ["client-item"]
    assert env == ["-e", "CW_BASE_URL=https://board.example.test",
                   "-e", "FEEDBACK_BASE_URL=https://board.example.test",
                   "-e", "CW_ACCESS_SECRET_SERVICE=secret-item",
                   "-e", "CW_ACCESS_CLIENT_ID=cid-123"]


def test_worktree_resolves_to_parent_project(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    wt = os.path.join(proj, ".claude", "worktrees", "x")
    os.makedirs(wt)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: "cid")
    assert "FEEDBACK_BASE_URL=https://board.example.test" in respawn.remote_board_env(wt)


def test_partial_set_refuses(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch,
                     "    board_base_url: https://board.example.test\n")
    with pytest.raises(respawn.BoardEnvError, match="missing"):
        respawn.remote_board_env(proj)


def test_unreadable_keychain_item_refuses(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: None)
    with pytest.raises(respawn.BoardEnvError, match="client-item"):
        respawn.remote_board_env(proj)


def test_missing_secret_item_refuses(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: "cid")
    monkeypatch.setattr(respawn, "keychain_item_exists", lambda s: False)
    with pytest.raises(respawn.BoardEnvError, match="secret-item"):
        respawn.remote_board_env(proj)


def test_second_call_reuses_first_read(tmp_path, monkeypatch):
    """The spawn after the kill phase must not depend on a second Keychain read."""
    proj = _registry(tmp_path, monkeypatch, FULL)
    reads = iter(["cid", None])
    monkeypatch.setattr(respawn, "keychain_value", lambda s: next(reads))
    first = respawn.remote_board_env(proj)
    assert respawn.remote_board_env(proj) == first


def test_security_hang_reads_as_missing(monkeypatch):
    def hang(*a, **k):
        raise respawn.subprocess.TimeoutExpired(cmd="security", timeout=10)
    monkeypatch.setattr(respawn.subprocess, "run", hang)
    assert respawn.keychain_value("x") is None
    assert respawn.keychain_item_exists("x") is False
