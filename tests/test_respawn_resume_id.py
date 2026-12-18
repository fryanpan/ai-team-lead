"""--resume-id resumes one named conversation instead of `--continue`.

`--continue` can resume another project's conversation, so respawn always names
one. --resume-id must only accept a
conversation whose transcript lives in the target cwd's own project dir.
"""
import importlib.util
import json
import os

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
