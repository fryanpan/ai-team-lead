"""The budget watch reads only the recent end of a transcript."""
import datetime
import importlib.util
import json
import os

import pytest

_spec = importlib.util.spec_from_file_location(
    "fbw", os.path.join(os.path.dirname(__file__), "..", "scripts",
                        "fleet_budget_watch.py"))
fbw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fbw)

NOW = datetime.datetime(2030, 1, 1, 12, tzinfo=datetime.timezone.utc)


def at(hours_ago):
    return NOW - datetime.timedelta(hours=hours_ago)


@pytest.fixture
def transcript(tmp_path, monkeypatch):
    """One 10-token turn a minute for 50 hours, each followed by a line with
    no timestamp, and a tail size far smaller than the file."""
    monkeypatch.setattr(fbw, "TAIL_START_BYTES", 2000)
    p = tmp_path / "s.jsonl"
    with open(p, "w") as f:
        for i in range(3000, 0, -1):
            f.write(json.dumps({
                "timestamp": at(i / 60).isoformat().replace("+00:00", "Z"),
                "requestId": f"r{i}", "message": {"model": "m", "usage": {
                    "input_tokens": 10}}}) + "\n")
            f.write('{"type": "summary"}\n')
    return str(p)


@pytest.mark.parametrize("hours", [0.5, 5, 30, 49, 1000])
def test_the_tail_gives_the_same_answer_as_the_whole_file(transcript, hours):
    want = min(3000, int(hours * 60))
    assert fbw.window_burn(transcript, at(hours), at(0.25)) == (
        want * 10, want, {"m": want * 10}, 150)


def test_only_the_tail_is_read(transcript):
    with fbw.open_at_tail(transcript, at(5)) as f:
        assert f.tell() > os.path.getsize(transcript) * 0.5


def test_context_comes_from_the_last_turn(transcript):
    assert fbw.session_context(transcript, at(1)) == (10, 60)


def test_an_idle_session_still_reports_its_context(transcript):
    later = NOW + datetime.timedelta(days=9)
    assert fbw.session_context(transcript, later) == (10, 0)


def test_a_record_written_late_is_still_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(fbw, "TAIL_START_BYTES", 400)
    p = tmp_path / "s.jsonl"
    order = [9, 8, 7, 4, 5.5, 3, 2, 1]   # 5.5h is out of order, after 4h
    p.write_text("".join(json.dumps({
        "timestamp": at(h).isoformat(), "requestId": str(h),
        "message": {"usage": {"input_tokens": 1}}}) + "\n" for h in order))
    assert fbw.window_burn(str(p), at(5))[0] == 4
