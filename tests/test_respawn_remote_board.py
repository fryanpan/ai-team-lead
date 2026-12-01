"""A peer whose board is served from another host gets that host in its launch env.

Without the board URL, the two access values and its board token, a session
keeps talking to the local server or starts with no board tools. Part of the
set is worse than none: the peer comes up looking healthy and cannot write.
"""
import importlib.util
import os

import pytest

_spec = importlib.util.spec_from_file_location(
    "respawn", os.path.join(os.path.dirname(__file__), "..", ".claude",
                            "skills", "respawn-sessions", "respawn.py"))
respawn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(respawn)

EMPTY_TOKEN = ["-e", "CW_BOARD_TOKEN_SERVICE="]


def _registry(tmp_path, monkeypatch, extra):
    proj = tmp_path / "proj"
    proj.mkdir()
    reg = tmp_path / "registry.yaml"
    reg.write_text("projects:\n  peer:\n    path: " + str(proj) + "\n"
                   "    session_name: \"Peer\"\n" + extra)
    monkeypatch.setattr(respawn, "REGISTRY_PATH", str(reg))
    monkeypatch.setattr(respawn, "_BOARD_ENV_CACHE", {})
    monkeypatch.setattr(respawn, "keychain_item_exists", lambda s: True)
    return str(proj)


FULL = ("    board_base_url: https://board.example.test\n"
        "    board_access_secret_service: secret-item\n"
        "    board_access_client_id_item: client-item   # read at spawn\n"
        "    board_token_service: token-item\n")


def test_no_board_fields_clears_an_inherited_token(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, "")
    assert respawn.remote_board_env(proj, "Peer") == EMPTY_TOKEN


def test_full_set_passes_every_value(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    seen = []
    monkeypatch.setattr(respawn, "keychain_value",
                        lambda s: seen.append(s) or "cid-123")
    env = respawn.remote_board_env(proj, "Peer")
    assert seen == ["client-item"]
    assert env == ["-e", "CW_BASE_URL=https://board.example.test",
                   "-e", "FEEDBACK_BASE_URL=https://board.example.test",
                   "-e", "CW_ACCESS_SECRET_SERVICE=secret-item",
                   "-e", "CW_ACCESS_CLIENT_ID=cid-123",
                   "-e", "CW_BOARD_TOKEN_SERVICE=token-item"]


def test_worktree_resolves_to_parent_project(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    wt = os.path.join(proj, ".claude", "worktrees", "x")
    os.makedirs(wt)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: "cid")
    assert "CW_BASE_URL=https://board.example.test" in respawn.remote_board_env(wt, "Peer")


def test_another_agent_is_not_handed_the_token(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: "cid")
    with pytest.raises(respawn.BoardEnvError, match="Peer Builder is not Peer"):
        respawn.remote_board_env(proj, "Peer Builder")


@pytest.mark.parametrize("drop", respawn.BOARD_FIELDS)
def test_partial_set_refuses(tmp_path, monkeypatch, drop):
    extra = "".join(l + "\n" for l in FULL.splitlines() if drop not in l)
    proj = _registry(tmp_path, monkeypatch, extra)
    with pytest.raises(respawn.BoardEnvError, match=f"missing {drop}"):
        respawn.remote_board_env(proj, "Peer")


def test_bad_service_name_refuses(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch,
                     FULL.replace("token-item", "token item"))
    monkeypatch.setattr(respawn, "keychain_value", lambda s: "cid")
    with pytest.raises(respawn.BoardEnvError, match="not a valid Keychain"):
        respawn.remote_board_env(proj, "Peer")


def test_unreadable_client_id_refuses(tmp_path, monkeypatch):
    proj = _registry(tmp_path, monkeypatch, FULL)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: None)
    with pytest.raises(respawn.BoardEnvError, match="client-item"):
        respawn.remote_board_env(proj, "Peer")


@pytest.mark.parametrize("item", ["secret-item", "token-item"])
def test_missing_item_refuses(tmp_path, monkeypatch, item):
    proj = _registry(tmp_path, monkeypatch, FULL)
    monkeypatch.setattr(respawn, "keychain_value", lambda s: "cid")
    monkeypatch.setattr(respawn, "keychain_item_exists", lambda s: s != item)
    with pytest.raises(respawn.BoardEnvError, match=item):
        respawn.remote_board_env(proj, "Peer")


def test_second_call_reuses_first_read(tmp_path, monkeypatch):
    """The spawn after the kill phase must not depend on a second Keychain read."""
    proj = _registry(tmp_path, monkeypatch, FULL)
    reads = iter(["cid", None])
    monkeypatch.setattr(respawn, "keychain_value", lambda s: next(reads))
    first = respawn.remote_board_env(proj, "Peer")
    assert respawn.remote_board_env(proj, "Peer") == first


def test_security_hang_reads_as_missing(monkeypatch):
    def hang(*a, **k):
        raise respawn.subprocess.TimeoutExpired(cmd="security", timeout=10)
    monkeypatch.setattr(respawn.subprocess, "run", hang)
    assert respawn.keychain_value("x") is None
    assert respawn.keychain_item_exists("x") is False
