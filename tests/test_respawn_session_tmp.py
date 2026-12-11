"""A spawn keeps its scratch files in the folder the local block names."""
import importlib.util
import os
import stat
import subprocess

_spec = importlib.util.spec_from_file_location(
    "respawn", os.path.join(os.path.dirname(__file__), "..", ".claude",
                            "skills", "respawn-sessions", "respawn.py"))
respawn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(respawn)


def _use(monkeypatch, tmp_dir):
    monkeypatch.setattr(respawn, "local_values",
                        lambda: {"session_tmp_dir": tmp_dir})


def test_the_folder_is_created_private_and_passed(tmp_path, monkeypatch):
    d = tmp_path / "big" / "claude-tmp"
    _use(monkeypatch, str(d))
    assert respawn.session_tmp_env() == ["-e", f"CLAUDE_CODE_TMPDIR={d}"]
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_a_home_path_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _use(monkeypatch, "~/claude-tmp")
    assert respawn.session_tmp_env() == [
        "-e", f"CLAUDE_CODE_TMPDIR={tmp_path}/claude-tmp"]


def test_the_spawn_command_carries_it(tmp_path, monkeypatch):
    d = tmp_path / "claude-tmp"
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    _use(monkeypatch, str(d))
    monkeypatch.setattr(respawn.subprocess, "run", run)
    for name, value in (("ensure_no_discord_state", None),
                        ("discord_state_dir_for", "/nonexistent/discord"),
                        ("registry_workspace_id_for", None),
                        ("account_env", []), ("remote_board_env", []),
                        ("claude_launcher", "claude"), ("resume_flag", ""),
                        ("direct_channel_flags", ""),
                        ("private_prompt_flag", "")):
        monkeypatch.setattr(respawn, name, lambda *a, _v=value, **k: _v)
    assert respawn.spawn_session_tmux("Some Name", "/nonexistent/project")
    cmd = next(c for c in seen if "new-session" in c)
    assert cmd[cmd.index(f"CLAUDE_CODE_TMPDIR={d}") - 1] == "-e"


def test_an_existing_folder_is_made_private(tmp_path, monkeypatch):
    d = tmp_path / "claude-tmp"
    d.mkdir(mode=0o755)
    _use(monkeypatch, str(d))
    respawn.session_tmp_env()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_a_sandboxed_lead_keeps_the_default_folder(tmp_path, monkeypatch):
    _use(monkeypatch, str(tmp_path / "claude-tmp"))
    monkeypatch.setattr(respawn, "SANDBOX_LEAD", "some-lead")
    assert respawn.session_tmp_env() == []
