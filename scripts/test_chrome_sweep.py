"""Tests for fleet_guard.py's daily delete of leftover headless Chrome profiles.

Run: python3 -m pytest scripts/test_chrome_sweep.py
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleet_guard as fg  # noqa: E402

NOW = 2_000_000_000.0
DAY = 24 * 3600


@pytest.fixture
def root(tmp_path):
    r = tmp_path.resolve() / "Chrome-headless"
    r.mkdir()
    return r


def make(root, name, age=2 * DAY):
    d = root / name
    d.mkdir()
    (d / "file").write_text("x")
    os.utime(d, (NOW - age, NOW - age))
    return d


def sweep(root, opened=("/dev/null",), **kw):
    log = []
    n = fg.sweep_chrome_profiles(
        root=str(root), stamp=str(root.parent / "stamp"), now=kw.pop("now", NOW),
        list_open=lambda: None if opened is None else list(opened),
        log=log.append, **kw)
    return n, log


def test_deletes_an_old_unused_profile(root):
    d = make(root, "scoped_dirA")
    n, log = sweep(root)
    assert n == 1 and not d.exists()
    assert "1 leftover" in log[0]


def test_keeps_a_profile_under_a_day_old(root):
    d = make(root, "scoped_dirA", age=DAY - 60)
    assert sweep(root)[0] == 0 and d.exists()


def test_keeps_a_profile_a_program_has_open(root):
    a, ab = make(root, "scoped_dirA"), make(root, "scoped_dirAB")
    assert sweep(root, opened=[str(a / "file")])[0] == 1
    assert a.exists() and not ab.exists()


def test_keeps_other_names_and_links(root, tmp_path):
    other = make(root, "Default")
    target = make(tmp_path, "target")
    link = root / "scoped_dirLink"
    link.symlink_to(target)
    os.utime(link, (NOW - 2 * DAY, NOW - 2 * DAY), follow_symlinks=False)
    n, log = sweep(root)
    assert n == 0 and "0 failed" in log[0]
    assert other.exists() and link.is_symlink() and target.exists()


def test_redirected_folder_deletes_nothing(root):
    d = make(root, "scoped_dirA")
    link = root.parent / "redirect"
    link.symlink_to(root)
    n, log = sweep(link)
    assert n is None and d.exists() and "could not read" in log[0]


def test_unreadable_open_files_deletes_nothing_and_retries(root):
    d = make(root, "scoped_dirA")
    n, log = sweep(root, opened=None)
    assert n is None and d.exists() and "could not read open files" in log[0]
    assert sweep(root)[0] == 1


def test_runs_at_most_once_a_day(root):
    assert sweep(root)[0] == 0
    d = make(root, "scoped_dirA")
    assert sweep(root, now=NOW + DAY - 60)[0] is None and d.exists()
    assert sweep(root, now=NOW + DAY + 60)[0] == 1


def test_failed_delete_is_reported_and_does_not_stop_the_rest(root):
    make(root, "scoped_dirA")
    make(root, "scoped_dirB")

    def remove(path):
        if path.endswith("A"):
            raise PermissionError("denied")

    n, log = sweep(root, remove=remove)
    assert n == 1 and "1 failed (first: denied)" in log[0]


def test_missing_folder_is_clean(root):
    assert sweep(root / "absent")[0] == 0


def test_lsof_sees_this_process(tmp_path):
    p = tmp_path.resolve() / "held"
    with open(p, "w"):
        assert str(p) in fg._list_open_paths()


@pytest.mark.parametrize("rc,ok", [(0, True), (1, True), (-9, False)])
def test_a_killed_lsof_is_not_a_full_list(monkeypatch, rc, ok):
    monkeypatch.setattr(fg.subprocess, "run", lambda *a, **k:
                        fg.subprocess.CompletedProcess(a, rc, "n/x/y\n", ""))
    assert fg._list_open_paths() == (["/x/y"] if ok else None)


def test_out_of_time_stops_and_the_next_run_continues(root):
    make(root, "scoped_dirA")
    make(root, "scoped_dirB")
    ticks = iter([0, 1, fg.CHROME_SWEEP_MAX_SEC + 1])
    n, log = sweep(root, clock=lambda: next(ticks))
    assert n == 1 and "out of time" in log[0]
    assert sweep(root)[0] == 1


def test_the_session_scratch_folder_counts_as_temp(monkeypatch):
    monkeypatch.setattr(fg, "SESSION_TMP_DIR", "/Volumes/X/claude-tmp")
    assert fg.is_temp_dir_path("/Volumes/X/claude-tmp/s/profile")
    assert not fg.is_temp_dir_path("/Volumes/X/claude-tmp2/profile")
