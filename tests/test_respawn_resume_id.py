"""--resume-id resumes one named conversation instead of `--continue`.

`--continue` can resume another project's conversation, so respawn always names
one. --resume-id must only accept a
conversation whose transcript lives in the target cwd's own project dir.
"""
import importlib.util
import json
import os
import sys

import pytest

_spec = importlib.util.spec_from_file_location(
    "respawn", os.path.join(os.path.dirname(__file__), "..", ".claude",
                            "skills", "respawn-sessions", "respawn.py"))
respawn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(respawn)

UUID = "807f469c-d67d-4941-b2db-0f0594f10ba5"


@pytest.fixture(autouse=True)
def _reset(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    reg = tmp_path / "registry.yaml"
    reg.write_text("projects: {}\n")
    monkeypatch.setattr(respawn, "REGISTRY_PATH", str(reg))
    respawn.RESUME_ID = None
    respawn.FORCE_FRESH = False
    respawn._RESUME_FLAGS.clear()
    yield
    respawn.RESUME_ID = None


def _write_transcript(tdir, uuid, cwd):
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, uuid + ".jsonl"), "w") as f:
        f.write(json.dumps({"type": "summary"}) + "\n")
        f.write(json.dumps({"type": "user", "cwd": cwd}) + "\n")


def _project(tmp_path, with_transcript=None, name="proj"):
    proj = tmp_path / "dev" / name
    proj.mkdir(parents=True)
    tdir = respawn.transcript_dir_for(str(proj))
    os.makedirs(tdir, exist_ok=True)
    if with_transcript:
        _write_transcript(tdir, with_transcript, os.path.realpath(str(proj)))
    return str(proj)


def test_rejects_non_uuid(tmp_path):
    proj = _project(tmp_path)
    assert "not a conversation id" in respawn.resume_id_problem(proj, "latest")


def test_rejects_transcript_from_another_cwd(tmp_path):
    proj = _project(tmp_path)
    other = tmp_path / "dev" / "other"
    other.mkdir()
    _write_transcript(respawn.transcript_dir_for(str(other)), UUID,
                      os.path.realpath(str(other)))
    assert "no transcript" in respawn.resume_id_problem(proj, UUID)


def test_rejects_colliding_folder_from_another_cwd(tmp_path):
    # foo_bar and foo-bar encode to the same project dir.
    proj = _project(tmp_path, name="foo-bar")
    other = tmp_path / "dev" / "foo_bar"
    other.mkdir()
    assert respawn.transcript_dir_for(str(other)) == respawn.transcript_dir_for(proj)
    _write_transcript(respawn.transcript_dir_for(proj), UUID,
                      os.path.realpath(str(other)))
    assert "ran in" in respawn.resume_id_problem(proj, UUID)


def test_accepts_own_transcript(tmp_path):
    proj = _project(tmp_path, with_transcript=UUID)
    assert respawn.resume_id_problem(proj, UUID) is None


def test_flag_uses_resume_when_set(tmp_path):
    proj = _project(tmp_path, with_transcript=UUID)
    respawn.RESUME_ID = UUID
    assert respawn.resume_flag(proj) == f" --resume {UUID}"


OTHER = "982df71d-fb9c-4e79-86df-c0c63ccd8de8"


def test_flag_resumes_own_conversation_by_id(tmp_path):
    """Never --continue: it can resume a session that cd'ed into this folder."""
    proj = _project(tmp_path, with_transcript=UUID)
    assert respawn.resume_flag(proj) == f" --resume {UUID}"


def _newer(proj, uuid, cwd, **extra):
    tdir = respawn.transcript_dir_for(proj)
    full = os.path.join(tdir, uuid + ".jsonl")
    with open(full, "w") as f:
        f.write(json.dumps({"type": "user", "cwd": cwd, **extra}) + "\n")
    old = os.path.join(tdir, UUID + ".jsonl")
    os.utime(old, (1, 1))
    return full


def test_flag_takes_the_newest_own_conversation(tmp_path):
    proj = _project(tmp_path, with_transcript=UUID)
    _newer(proj, OTHER, os.path.realpath(proj), entrypoint="cli")
    assert respawn.resume_flag(proj) == f" --resume {OTHER}"


def test_flag_skips_a_newer_conversation_from_another_project(tmp_path):
    proj = _project(tmp_path, with_transcript=UUID)
    _newer(proj, OTHER, str(tmp_path / "dev" / "elsewhere"))
    assert respawn.resume_flag(proj) == f" --resume {UUID}"


def test_flag_skips_a_newer_one_shot_run(tmp_path):
    proj = _project(tmp_path, with_transcript=UUID)
    _newer(proj, OTHER, os.path.realpath(proj), entrypoint="sdk-cli")
    assert respawn.resume_flag(proj) == f" --resume {UUID}"


def test_flag_accepts_a_conversation_from_the_projects_own_worktree(tmp_path):
    proj = _project(tmp_path)
    cwd = os.path.join(os.path.realpath(proj), ".claude", "worktrees", "x")
    _write_transcript(respawn.transcript_dir_for(proj), UUID, cwd)
    assert respawn.resume_flag(proj) == f" --resume {UUID}"


def test_flag_empty_when_only_another_projects_conversation_is_there(tmp_path):
    proj = _project(tmp_path)
    _write_transcript(respawn.transcript_dir_for(proj), UUID,
                      str(tmp_path / "dev" / "elsewhere"))
    assert respawn.resume_flag(proj) == ""


def test_transcript_dir_encodes_spaces(tmp_path):
    got = respawn.transcript_dir_for(str(tmp_path / "My Drive" / "a_b.c"))
    assert got.endswith("-My-Drive-a-b-c")


def test_flag_empty_without_history(tmp_path):
    proj = _project(tmp_path)
    assert respawn.resume_flag(proj) == ""


def test_main_refuses_without_single_at(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["respawn.py", "--resume-id", UUID])
    with pytest.raises(SystemExit):
        respawn.main()


def test_main_aborts_on_wrong_transcript(tmp_path, monkeypatch):
    proj = _project(tmp_path)
    monkeypatch.setattr("sys.argv", ["respawn.py", "--at", proj, "--resume-id", UUID])
    assert respawn.main() == 2
    assert respawn.RESUME_ID is None


def test_main_refuses_repeated_resume_id(tmp_path, monkeypatch):
    proj = _project(tmp_path, with_transcript=UUID)
    monkeypatch.setattr("sys.argv", ["respawn.py", "--at", proj,
                                      "--resume-id", UUID, "--resume-id", UUID])
    with pytest.raises(SystemExit):
        respawn.main()


def _only(proj, cwd, *lines):
    """One transcript for `proj`, starting at `cwd`, plus extra raw entries."""
    tdir = respawn.transcript_dir_for(proj)
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, UUID + ".jsonl"), "w") as f:
        for entry in lines or ({"type": "user"},):
            f.write(json.dumps({"cwd": cwd, **entry}) + "\n")


@pytest.mark.parametrize("home,start", [
    (".claude/worktrees/x", ""),            # moved from main into a worktree
    ("", "worktrees/feature-x"),            # a worktree outside .claude
    ("", "src"),                            # cleared while in a subfolder
])
def test_own_conversation_may_start_anywhere_in_the_project(tmp_path, home, start):
    proj = os.path.realpath(_project(tmp_path))
    path = os.path.join(proj, home) if home else proj
    os.makedirs(path, exist_ok=True)
    os.makedirs(os.path.join(proj, ".git"))
    _only(path, os.path.join(proj, start) if start else proj)
    assert respawn.own_conversation(path) == UUID


def test_a_sibling_with_the_same_prefix_is_another_project(tmp_path):
    proj = os.path.realpath(_project(tmp_path))
    _only(proj, proj + "-two")
    assert respawn.own_conversation(proj) is None


def test_home_skips_a_worktree_that_holds_only_one_shot_runs(tmp_path):
    proj = os.path.realpath(_project(tmp_path, with_transcript=UUID))
    tree = os.path.join(proj, ".claude", "worktrees", "x")
    os.makedirs(tree)
    _only(tree, tree, {"type": "user", "entrypoint": "sdk-cli"})
    assert respawn.resolve_home_path(tree) == proj


def test_one_shot_run_continued_by_hand_is_resumed(tmp_path):
    proj = os.path.realpath(_project(tmp_path))
    _only(proj, proj, {"type": "user", "entrypoint": "sdk-cli"},
          {"type": "user", "entrypoint": "cli"})
    assert respawn.own_conversation(proj) == UUID


def test_transcript_without_a_turn_is_skipped(tmp_path):
    proj = os.path.realpath(_project(tmp_path, with_transcript=UUID))
    _newer(proj, OTHER, proj, type="attachment")
    assert respawn.own_conversation(proj) == UUID


def test_unreadable_transcripts_are_skipped(tmp_path):
    proj = os.path.realpath(_project(tmp_path, with_transcript=UUID))
    tdir = respawn.transcript_dir_for(proj)
    os.symlink("/nonexistent", os.path.join(tdir, OTHER + ".jsonl"))
    with open(os.path.join(tdir, "a" * 8 + OTHER[8:] + ".jsonl"), "wb") as f:
        f.write(b"\xe2\x80\n")
    assert respawn.own_conversation(proj) == UUID


def test_scan_of_a_large_transcript_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(respawn, "_SCAN_BYTES", 200)
    proj = os.path.realpath(_project(tmp_path))
    filler = [{"type": "filler", "entrypoint": "middle"}] * 50
    _only(proj, proj, {"type": "user"}, *filler, {"type": "user", "entrypoint": "sdk-cli"})
    facts = respawn.read_transcript_facts(
        os.path.join(respawn.transcript_dir_for(proj), UUID + ".jsonl"))
    assert facts.has_turn and facts.start_cwd == proj


def test_note_warns_when_history_exists_but_none_is_resumable(tmp_path):
    proj = os.path.realpath(_project(tmp_path))
    _only(proj, str(tmp_path / "dev" / "elsewhere"))
    assert respawn.context_note(proj).startswith("EMPTY CONTEXT")


def test_choice_made_before_the_kill_is_the_one_used(tmp_path):
    proj = os.path.realpath(_project(tmp_path, with_transcript=UUID))
    assert respawn.context_note(proj) == f"resumes {UUID}"
    _newer(proj, OTHER, proj)
    assert respawn.resume_flag(proj) == f" --resume {UUID}"


def test_conversation_survives_a_project_rename(tmp_path):
    proj = os.path.realpath(_project(tmp_path))
    _only(proj, str(tmp_path / "old-name"), {"type": "user"}, {"type": "user", "cwd": proj})
    assert respawn.own_conversation(proj) == UUID
    assert respawn.resume_id_problem(proj, UUID) is None


def test_deleted_folder_of_a_live_project_is_not_a_rename(tmp_path):
    proj = os.path.realpath(_project(tmp_path))
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    for gone in ("tmp", ".claude/worktrees/x"):
        _only(proj, str(other / gone), {"type": "user"}, {"type": "user", "cwd": proj})
        assert respawn.own_conversation(proj) is None


def test_a_shared_worktrees_folder_is_not_one_project(tmp_path):
    a, b = (os.path.realpath(tmp_path / "worktrees" / n) for n in "ab")
    assert not respawn.in_same_project(a, b)


def test_two_spawns_of_one_conversation_are_reported(tmp_path):
    proj = os.path.realpath(_project(tmp_path, with_transcript=UUID))
    assert respawn.shared_conversations([("One", proj)]) == []
    assert respawn.shared_conversations([("One", proj), ("Two", proj)]) == [
        f"One, Two would all resume {UUID}"]


def test_main_refuses_to_share_a_conversation(tmp_path, monkeypatch, capsys):
    proj = os.path.realpath(_project(tmp_path, with_transcript=UUID))
    monkeypatch.setattr(respawn, "collect_running_targets", lambda *a, **k: [("One", proj)])
    monkeypatch.setattr(respawn, "select_targets",
                        lambda *a, **k: ([("One", proj), ("Two", proj)], [], []))
    monkeypatch.setattr(sys, "argv", ["respawn.py", "--mode", "running"])  # dry run
    assert respawn.main() == 1
    assert "would all resume" in capsys.readouterr().err
