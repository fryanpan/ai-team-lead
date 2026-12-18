"""Tests for scripts/blocked_claim_check.py.

Run: uv run --with pytest python -m pytest tests/test_blocked_claim_check.py

The board server and GitHub are replaced by FakeSources, which answers in the
server's own shapes (task rows from GET /workspaces/<ws>/tasks?format=json,
threads from GET /workspaces/<ws>/docs/task:<id>/threads, and `gh pr view
--json state,mergedAt,closedAt,reviewDecision`). fixtures/blocked_claim_task.json
is one real task row captured from server 0.1.413 on 2026-12-17, with every
free-text value replaced by "text" and every id renamed; its keys and nesting
are the server's.
"""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import blocked_claim_check as bc  # noqa: E402

NOW = 1_800_000_000_000          # a fixed clock, in ms
HOUR = 3_600_000
WS = "w-board001"
AGENT = {"id": "agent-builder", "name": "Builder", "kind": "known"}
PERSON = {"id": "user-owner01", "name": "Owner", "kind": "known"}


def task(tid, status="todo", **kw):
    row = {"id": tid, "workspaceId": WS, "title": f"title of {tid}", "assignee": "Builder",
           "assigneeKind": "agent", "goal": "g-goal00001", "order": 1,
           "status": status, "after": [], "links": [], "transitions": [], "notes": [],
           "createdAt": NOW - 100 * HOUR, "updatedAt": NOW - HOUR}
    row.update(kw)
    return row


def item(rid, answered_at=None, withdrawn_at=None, detail="", options=()):
    r = {"id": rid, "createdAt": NOW - 50 * HOUR, "createdBy": "Builder",
         "review": {"shape": "decision", "headline": f"headline {rid}", "detail": detail,
                    "options": [{"id": f"o{i}", "label": l, "detail": d} for i, (l, d) in enumerate(options)]}}
    if answered_at:
        r["answer"] = {"text": "Go", "by": "Owner", "ts": answered_at, "answeredWith": "o0"}
    if withdrawn_at:
        r["review"]["withdrawnAt"] = withdrawn_at
    return r


def wait(what, declared=NOW - HOUR, until=NOW + 4 * HOUR):
    return {"what": what, "since": declared, "declaredAt": declared, "until": until, "by": "Builder"}


def note(text, ts=NOW - 2 * HOUR):
    return {"ts": ts, "kind": "status", "text": text, "agent": "Builder"}


def comment(author, text, ts):
    return {"id": f"c{ts}", "author": author, "text": text, "ts": ts}


class FakeSources:
    def __init__(self, boards, threads=None, prs=None, linked=None, fail=(), goals=None):
        self.boards, self._threads, self._prs = boards, threads or {}, prs or {}
        self._goals = goals or {}
        self._linked, self.fail = linked or {}, set(fail)
        self.pr_calls, self.thread_calls = [], []

    def tasks(self, ws):
        if ("board", ws) in self.fail:
            raise bc.SourceError(f"GET /workspaces/{ws}/tasks: connection refused")
        return self.boards[ws]

    def goals(self, ws):
        if ("goals", ws) in self.fail:
            raise bc.SourceError(f"GET /workspaces/{ws}: connection refused")
        # The default task's goal is live unless a test says otherwise.
        return {"g-goal00001": {"status": "todo"}, **self._goals.get(ws, {})}

    def threads(self, ws, tid):
        self.thread_calls.append(tid)
        if ("threads", tid) in self.fail:
            raise bc.SourceError(f"GET threads of {tid}: timed out")
        return self._threads.get(tid, [])

    def thread(self, ws, doc, thid):
        return self._linked[thid]

    def pr(self, repo, n):
        self.pr_calls.append((repo, n))
        v = self._prs[(repo, n)]
        if isinstance(v, Exception):
            raise v
        return v


def judge_all(rows, repos=("owner/repo",), **kw):
    src = FakeSources({WS: rows}, **kw)
    results, errors = bc.run([WS], src, NOW, {WS: list(repos)})
    return {r["task"]: r for r in results}, errors, src


def one(rows, tid, **kw):
    return judge_all(rows, **kw)[0].get(tid)


# --- registry ---------------------------------------------------------------------

def test_registry_maps_each_board_to_its_repos_and_skips_projects_without_a_board():
    text = (
        "local:\n  hive_url: http://h\n"
        "projects:\n"
        "  alpha:\n    path: ~/dev/alpha\n    workspace_id: w-shrd0001   # a comment\n    repo: o/alpha\n"
        "  beta:\n    workspace_id: w-shrd0001\n    repo: o/beta\n"
        "  gamma:\n    repo: o/gamma\n"
        "  delta:\n    workspace_id: \"w-solo0001\"\n"
    )
    assert bc.parse_registry(text) == {"w-shrd0001": ["o/alpha", "o/beta"], "w-solo0001": []}


# --- what counts as a claim ----------------------------------------------------------

def test_a_declared_wait_that_has_lapsed_is_not_a_claim():
    t = task("t-subj0001", "in-progress", externalWait=wait("the owner", until=NOW - 1))
    assert one([t], "t-subj0001") is None


QUOTED_ONLY_NOTE = ("the claim is only in quoted text; whether it is the agent's own "
                    "claim is not guessed")


def test_a_negated_wait_is_not_a_claim_and_a_quoted_one_is_could_not_judge():
    t1 = task("t-subj0001", notes=[note("The fix shipped, so nothing is blocked now.")])
    t2 = task("t-subj0002", notes=[note('Edited the status comment to "Waiting on the owner".')])
    got, _, _ = judge_all([t1, t2])
    assert set(got) == {"t-subj0002"}
    assert got["t-subj0002"]["verdict"] == bc.UNJUDGED
    assert got["t-subj0002"]["unjudged"] == [QUOTED_ONLY_NOTE]


def test_a_wait_mentioned_in_passing_on_a_worked_row_is_not_a_claim_but_one_about_the_row_is():
    passing = task("t-subj0001", "in-progress",
                   notes=[note("Started the design. The memory check waits for a phone run.")])
    about_row = task("t-subj0002", "in-progress",
                     notes=[note("Built the parser. This task now waits on the owner's call.")])
    got, _, _ = judge_all([passing, about_row])
    assert set(got) == {"t-subj0002"}


def test_a_triage_row_is_not_judged():
    t = task("t-subj0001", "triage", notes=[note("Blocked on the owner's answer.")])
    assert one([t], "t-subj0001") is None


def test_an_edge_onto_agent_work_with_nothing_said_is_plan_order_not_a_claim():
    dep = task("t-blkr0001", "todo")
    t = task("t-subj0001", after=["t-blkr0001"])
    assert one([dep, t], "t-subj0001") is None


def test_only_the_latest_statement_counts():
    t = task("t-subj0001", notes=[note("Blocked on the owner.", NOW - 5 * HOUR),
                                    note("Wrote the tests; two left.", NOW - HOUR)])
    assert one([t], "t-subj0001") is None


# --- cleared ---------------------------------------------------------------------------

def test_a_wait_naming_an_open_item_is_cleared():
    other = task("t-hold0001", reviews=[item("r-openitem01")])
    t = task("t-subj0001", "in-progress", externalWait=wait("the owner's answer on r-openitem01"))
    r = one([other, t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert any("r-openitem01" in h for h in r["held"])


def test_an_edge_onto_a_person_owned_task_is_cleared():
    dep = task("t-blkr0001", assignee="Owner", assigneeKind="person")
    t = task("t-subj0001", after=["t-blkr0001"],
             transitions=[{"ts": NOW - 3 * HOUR, "from": "todo", "to": "in-progress", "by": AGENT}])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert r["held"] == ["task t-blkr0001 is open and assigned to a person (Owner)"]


def test_an_agent_work_edge_beside_an_open_ask_to_a_person_is_cleared():
    dep = task("t-blkr0001", "todo")
    t = task("t-subj0001", after=["t-blkr0001"], reviews=[item("r-openitem01")],
             notes=[note("Waiting on the owner's answer to r-openitem01.")])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert r["weak_beside_held"] and "t-blkr0001" in r["weak_beside_held"][0]


# --- flagged -------------------------------------------------------------------------

def test_a_claim_on_an_item_the_owner_already_answered_is_flagged():
    t = task("t-subj0001", reviews=[item("r-answered1", answered_at=NOW - 10 * HOUR)],
             notes=[note("Blocked on r-answered1.", NOW - 2 * HOUR)])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("named item r-answered1 was answered")
    assert r["evidence"][0].endswith("before the claim")


def test_a_claim_on_a_withdrawn_item_is_flagged():
    t = task("t-subj0001", reviews=[item("r-withdrwn1", withdrawn_at=NOW - 3 * HOUR)],
             notes=[note("Waits on r-withdrwn1.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("named item r-withdrwn1 was withdrawn")


def test_a_wait_that_names_nothing_a_person_holds_is_flagged():
    t = task("t-subj0001", "in-progress", externalWait=wait("Bryan to review the draft"))
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"] == ["the claim names no open item, person-owned task, open PR or open "
                             "thread, and the task has no open item for a person"]


def test_a_claim_on_agent_work_alone_is_flagged():
    dep = task("t-blkr0001", "in-progress", assignee="Other agent")
    t = task("t-subj0001", after=["t-blkr0001"], notes=[note("Waits on t-blkr0001 and on Bryan to approve.")])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"] == ["blocker task t-blkr0001 is agent work (Other agent, in-progress) "
                             "with no open item for a person"]


def test_a_claim_on_a_finished_task_is_flagged():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note("Blocked until t-blkr0001 lands.")])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0] == "named blocker task t-blkr0001 is done"


def test_the_baton_case_an_option_that_lets_the_agent_prep_first_does_not_beat_a_held_item():
    baton = task("t-batn0001", reviews=[item("r-batonitem", options=[
        ("Prep, you upload", "I stage the files locally; you upload them."),
        ("Wait", "Nothing happens until you do it all.")])])
    t = task("t-subj0001", after=["t-batn0001"], notes=[note("Blocked on the docs baton.")])
    r = one([baton, t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert any('offers option "Prep, you upload"' in e for e in r["weak_beside_held"])


def test_an_item_whose_own_text_says_nothing_waits_on_it_does_not_beat_a_held_item():
    t = task("t-subj0001", reviews=[item("r-openitem01", detail="Keep or discard? Declining will not block deploy.")],
             notes=[note("Blocked on r-openitem01.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert r["weak_beside_held"] == ["open item r-openitem01 says in its own text that it will not block"]


@pytest.mark.parametrize("text", ["PRs #7 and #8", "PRs 7, 8", "PR #7/#8", "PR #7 and PR #8"])
def test_every_pr_in_a_list_is_checked(text):
    t = task("t-subj0001", notes=[note(f"Waiting on {text}.")])
    prs = {("owner/repo", 7): {"state": "OPEN"}, ("owner/repo", 8): {"state": "MERGED", "mergedAt": "x"}}
    r, _, src = judge_all([t], prs=prs)
    assert sorted(src.pr_calls) == [("owner/repo", 7), ("owner/repo", 8)]
    assert r["t-subj0001"]["verdict"] == bc.FLAGGED


def test_a_resolved_linked_thread_ending_on_an_agent_is_not_held():
    linked = {"th9": {"id": "th9", "status": "resolved",
                      "comments": [comment(AGENT, "Question for you", NOW - HOUR)]}}
    t = task("t-subj0001", notes=[note("Waiting on Bryan.")],
             links=[{"kind": "thread", "docId": "d-doc000001", "threadId": "th9"}])
    r = one([t], "t-subj0001", linked=linked)
    assert r["held"] == []


def test_the_same_board_given_twice_is_read_once(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(bc, "run", lambda boards, *a, **k: (seen.append(list(boards)) or ([], {})))
    monkeypatch.setattr(bc, "parse_registry", lambda text: {})
    bc.main(["--server", "http://x", "--registry", __file__, "--board", WS, "--board", WS])
    assert seen == [[WS]]


def test_a_person_speaking_last_on_the_tasks_thread_is_flagged():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(AGENT, "Here is the question.", NOW - 6 * HOUR),
        comment(PERSON, "Go ahead with the first part.", NOW - 3 * HOUR)]}]}
    r = one([t], "t-subj0001", threads=threads)
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("a person commented last on an open thread")
    assert "Go ahead with the first part." in r["evidence"][0]


# --- pull requests ---------------------------------------------------------------------

def test_a_claim_on_a_merged_pr_is_flagged_and_an_open_unreviewed_one_is_cleared():
    merged = task("t-subj0001", notes=[note("Waiting on PR #12 to land.")])
    open_ = task("t-subj0002", notes=[note("Waiting on review of PR #13.")])
    prs = {("owner/repo", 12): {"state": "MERGED", "mergedAt": "2026-12-01T00:00:00Z"},
           ("owner/repo", 13): {"state": "OPEN", "reviewDecision": "REVIEW_REQUIRED"}}
    got, _, _ = judge_all([merged, open_], prs=prs)
    assert got["t-subj0001"]["verdict"] == bc.FLAGGED
    assert got["t-subj0001"]["evidence"] == ["named PR owner/repo#12 was merged 2026-12-01T00:00:00Z"]
    assert got["t-subj0002"]["verdict"] == bc.CLEARED


def test_a_pr_named_outside_the_claim_sentence_is_not_read_as_the_blocker():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("PR #12 merged as abc123. This still waits on r-openitem01.")])
    r, _, src = judge_all([t])
    assert src.pr_calls == []
    assert r["t-subj0001"]["verdict"] == bc.CLEARED


def test_a_pr_that_cannot_be_read_is_could_not_judge_not_cleared():
    t = task("t-subj0001", notes=[note("Waiting on PR #12.")])
    prs = {("owner/repo", 12): bc.SourceError("gh pr view owner/repo#12: HTTP 502")}
    r = one([t], "t-subj0001", prs=prs)
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["gh pr view owner/repo#12: HTTP 502"]


def test_a_bare_pr_number_on_a_board_with_two_repos_is_could_not_judge():
    t = task("t-subj0001", notes=[note("Waiting on PR #12.")])
    r = judge_all([t], repos=("o/a", "o/b"))[0]["t-subj0001"]
    assert r["verdict"] == bc.UNJUDGED
    assert "maps to 2 repos" in r["unjudged"][0]


# --- sources that fail ------------------------------------------------------------------

def test_unreadable_threads_make_an_otherwise_cleared_task_could_not_judge():
    t = task("t-subj0001", externalWait=wait("r-openitem01"), reviews=[item("r-openitem01")])
    r = one([t], "t-subj0001", fail={("threads", "t-subj0001")})
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"][0].startswith("task threads unreadable")


def test_a_row_in_an_unexpected_shape_is_could_not_judge_and_the_rest_still_run():
    broken = task("t-subj0001", reviews=["not a review item"], notes=[note("Waits on the owner.")])
    fine = task("t-subj0002", "in-progress", externalWait=wait("Bryan to approve the run"))
    got, _, _ = judge_all([broken, "not a task row", fine])
    assert got["t-subj0001"]["verdict"] == bc.UNJUDGED
    assert got["t-subj0001"]["unjudged"][0].startswith("judging this row failed:")
    assert got["t-subj0002"]["verdict"] == bc.FLAGGED


def test_an_unreadable_board_is_reported_loudly_and_exits_3():
    t = task("t-subj0001", externalWait=wait("r-openitem01"), reviews=[item("r-openitem01")])
    src = FakeSources({WS: [t], "w-board002": []}, fail={("board", "w-board002")})
    results, errors = bc.run([WS, "w-board002"], src, NOW, {WS: []})
    out = bc.report(results, errors, 2, verbose=False)
    assert "!! BOARD COULD NOT BE READ: w-board002" in out
    assert out.splitlines()[0].startswith("Blocked-claim check: 1 of 2 boards read.")
    assert bc.exit_code(results, errors) == 3


def test_the_report_lists_could_not_judge_apart_from_cleared():
    t = task("t-subj0001", notes=[note("Waiting on PR #12.")])
    results, errors = bc.run([WS], FakeSources({WS: [t]}, prs={("owner/repo", 12): bc.SourceError("gh down")}),
                             NOW, {WS: ["owner/repo"]})
    out = bc.report(results, errors, 1, verbose=True)
    assert "1 flagged" not in out and "0 cleared, 1 could not be judged" in out
    assert "!! COULD NOT JUDGE (1). These are NOT cleared:" in out
    assert "CLEARED (" not in out


# --- real-shaped input ---------------------------------------------------------------

def test_a_task_row_in_the_servers_own_shape_is_judged():
    row = json.loads((HERE / "fixtures/blocked_claim_task.json").read_text())
    holder = task("t-hold0001", reviews=[item("r-openitem01")])
    row = copy.deepcopy(row)
    row["workspaceId"] = WS
    row["externalWait"].update(what="the owner's answer on r-openitem01",
                               declaredAt=NOW - HOUR, until=NOW + HOUR)
    r = one([holder, row], row["id"])
    assert r["verdict"] == bc.CLEARED
    assert r["held"] == ["open item r-openitem01: headline r-openitem01"]


# --- command line ---------------------------------------------------------------------

def test_without_a_server_address_it_says_could_not_run(tmp_path):
    reg = tmp_path / "registry.yaml"
    reg.write_text("local:\n  hive_url: http://h\nprojects:\n  a:\n    workspace_id: w-board001\n")
    env = {"PATH": "/usr/bin:/bin", "TEAM_LEAD_LOCAL_CONFIG": str(reg)}
    out = subprocess.run([sys.executable, str(SCRIPTS / "blocked_claim_check.py"), "--registry", str(reg)],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 2
    assert out.stdout.startswith("COULD NOT RUN:") and "board_server_url" in out.stdout
    assert "Traceback" not in out.stderr


@pytest.mark.parametrize("verdicts,errors,code", [
    ([bc.CLEARED], {}, 0), ([bc.CLEARED, bc.FLAGGED, bc.UNJUDGED], {}, 1),
    ([bc.CLEARED, bc.UNJUDGED], {}, 3), ([], {"w-x": "down"}, 3)])
def test_exit_code_separates_flagged_from_could_not_judge(verdicts, errors, code):
    assert bc.exit_code([{"verdict": v} for v in verdicts], errors) == code


# --- review round 1 ----------------------------------------------------------------------

def test_an_after_edge_to_a_task_on_no_board_read_is_could_not_judge():
    t = task("t-subj0001", after=["t-gone0001"], notes=[note("Blocked on the owner.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["after edge to task t-gone0001, which is on no board read"]


def test_a_weak_finding_beside_a_source_that_could_not_be_read_is_could_not_judge():
    dep = task("t-blkr0001", "in-progress", assignee="Other agent")
    t = task("t-subj0001", notes=[note("Waiting on t-blkr0001 and PR #12.")])
    prs = {("owner/repo", 12): bc.SourceError("gh down")}
    r = one([dep, t], "t-subj0001", prs=prs)
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["gh down"]


def test_unreadable_threads_make_even_a_strong_finding_could_not_judge():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note("Blocked until t-blkr0001 lands.")])
    r = one([dep, t], "t-subj0001", fail={("threads", "t-subj0001")})
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"][0].startswith("task threads unreadable")


def test_unreadable_threads_on_a_row_with_nothing_said_elsewhere_is_could_not_judge():
    t = task("t-subj0001")
    r = one([t], "t-subj0001", fail={("threads", "t-subj0001")})
    assert r is not None and r["verdict"] == bc.UNJUDGED


def test_a_statement_after_a_declared_wait_supersedes_it():
    t = task("t-subj0001", "in-progress", externalWait=wait("the next CI failure", declared=NOW - 3 * HOUR),
             notes=[note("Wrote the tests; two left.", NOW - HOUR)])
    assert one([t], "t-subj0001") is None


def test_a_declared_wait_after_the_last_statement_still_stands():
    t = task("t-subj0001", "in-progress", externalWait=wait("Bryan to review the failure", declared=NOW - HOUR),
             notes=[note("Wrote the tests; two left.", NOW - 3 * HOUR)])
    assert one([t], "t-subj0001")["verdict"] == bc.FLAGGED


def test_an_item_with_no_review_key_is_read_not_failed():
    t = task("t-subj0001", reviews=[{"id": "r-nokey0001"}], notes=[note("Blocked on r-nokey0001.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert r["held"] == ["open item r-nokey0001: "]


def test_person_comments_with_no_timestamp_are_read_not_failed():
    t = task("t-subj0001", reviews=[item("r-openitem01")], notes=[note("Waiting on r-openitem01.")])
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(PERSON, "First.", None), comment(PERSON, "Second.", None)]}]}
    r = one([t], "t-subj0001", threads=threads)
    assert r["verdict"] == bc.CLEARED


class _Resp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def test_an_http_protocol_error_is_a_source_error(monkeypatch):
    import http.client

    def boom(url, timeout):
        raise http.client.BadStatusLine("garbage")
    monkeypatch.setattr(bc.urllib.request, "urlopen", boom)
    with pytest.raises(bc.SourceError):
        bc.Sources("http://board.test").tasks(WS)


def test_a_404_on_a_task_body_doc_means_no_threads(monkeypatch):
    import urllib.error

    def not_found(url, timeout):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(bc.urllib.request, "urlopen", not_found)
    src = bc.Sources("http://board.test")
    assert src.threads(WS, "t-subj0001") == []
    with pytest.raises(bc.SourceError):
        src.tasks(WS)


def test_a_500_on_a_task_body_doc_is_a_source_error(monkeypatch):
    import urllib.error

    def err(url, timeout):
        raise urllib.error.HTTPError(url, 500, "Server Error", {}, None)
    monkeypatch.setattr(bc.urllib.request, "urlopen", err)
    with pytest.raises(bc.SourceError):
        bc.Sources("http://board.test").threads(WS, "t-subj0001")


def test_a_bare_hash_number_is_not_read_as_a_pr():
    t = task("t-subj0001", notes=[note("Waiting on issue #12 upstream.")])
    got, _, src = judge_all([t])
    assert src.pr_calls == []
    assert got["t-subj0001"]["verdict"] == bc.FLAGGED


def test_an_option_with_only_a_person_part_is_not_an_agent_part():
    t = task("t-subj0001", reviews=[item("r-openitem01", options=[
        ("Sign it", "You sign the contract."), ("Prepare a counter", "Draft other terms.")])],
             notes=[note("Waiting on r-openitem01.")])
    assert one([t], "t-subj0001")["verdict"] == bc.CLEARED


def test_a_claim_in_a_resolved_thread_is_not_the_standing_statement():
    t = task("t-subj0001")
    threads = {"t-subj0001": [{"id": "th1", "status": "resolved", "comments": [
        comment(AGENT, "Blocked on the owner.", NOW - HOUR)]}]}
    assert one([t], "t-subj0001", threads=threads) is None


def test_a_transition_note_a_person_wrote_is_not_the_agents_claim():
    t = task("t-subj0001", transitions=[{"ts": NOW - HOUR, "from": "in-progress", "to": "todo",
                                         "by": {"id": "user-owner01", "name": "Owner", "kind": "person"},
                                         "note": "Blocked on the vendor quote."}])
    assert one([t], "t-subj0001") is None


def test_threads_are_not_fetched_for_triage_rows():
    t = task("t-subj0001", "triage")
    _, _, src = judge_all([t])
    assert src.thread_calls == []


@pytest.mark.parametrize("author", [
    {"id": "known-owner", "name": "Owner", "kind": "known"},
    {"id": "anon-1234", "name": "Guest", "kind": "anon"},
    {"id": "x", "name": "Owner", "kind": "Person"}])
def test_a_person_is_counted_the_way_the_server_counts_one(author):
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(author, "Go ahead with the first part.", NOW - 3 * HOUR)]}]}
    r = one([t], "t-subj0001", threads=threads)
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("a person commented last on an open thread")


@pytest.mark.parametrize("author", [
    {"id": "known-agent", "name": "X", "kind": "known"},
    {"id": "x", "name": "Agent", "kind": "known"},
    {"id": "x", "name": "X", "kind": "agent"},
    {"id": "x", "name": "X"}])
def test_an_agent_is_counted_the_way_the_server_counts_one(author):
    assert bc.is_person_author(author) is False


def test_ids_named_outside_the_claim_sentence_are_not_the_blocker():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("Finished t-blkr0001. Still blocked on the owner.")])
    r = one([dep, t], "t-subj0001")
    assert not any("t-blkr0001 is done" in e for e in r["evidence"])
    assert r["verdict"] == bc.UNJUDGED


def test_a_task_assigned_to_human_is_held_by_a_person():
    dep = task("t-blkr0001", assignee="human", assigneeKind=None)
    t = task("t-subj0001", notes=[note("Waits on t-blkr0001.")])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert r["held"] == ["task t-blkr0001 is open and assigned to a person (human)"]


def test_a_hyphenated_word_is_not_a_task_id():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("Blocked on the t-shirt-art mockup in r-openitem01.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED and r["unjudged"] == []


# --- review round 2 ----------------------------------------------------------------------

def test_an_item_whose_tell_me_more_the_agent_never_answered_is_not_held():
    it = item("r-openitem01")
    it["infoRequests"] = [{"text": "What would the second option cost?", "by": "Owner", "ts": NOW - HOUR,
                           "threadId": "th9"}]
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - 2 * HOUR)])
    r = one([t], "t-subj0001", threads={"t-subj0001": [{"id": "th9", "status": "open", "comments": [comment(PERSON, "Why?", NOW - 3 * HOUR)]}]})
    assert r["verdict"] == bc.FLAGGED
    assert r["held"] == []
    assert r["evidence"][0].startswith("open item r-openitem01: a person asked for more")


def test_a_tell_me_more_answered_by_a_revision_leaves_the_item_held():
    it = item("r-openitem01")
    it["infoRequests"] = [{"text": "What would it cost?", "by": "Owner", "ts": NOW - 3 * HOUR, "threadId": "th9"}]
    it["revisions"] = [{"at": NOW - 2 * HOUR, "by": "Builder", "headline": "old"}]
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - 4 * HOUR)])
    assert one([t], "t-subj0001")["verdict"] == bc.CLEARED
    # On another task's item, the revision is the only reply there is.
    holder = task("t-hold0001", reviews=[copy.deepcopy(it)])
    t2 = task("t-subj0002", notes=[note("Waiting on t-hold0001.", NOW - 4 * HOUR)])
    assert one([holder, t2], "t-subj0002")["verdict"] == bc.CLEARED


def test_filing_or_revising_an_item_is_an_agent_reply_to_a_person_comment():
    filed = item("r-openitem01")
    filed["createdAt"] = NOW - 3 * HOUR + 300_000
    t = task("t-subj0001", reviews=[filed], notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(PERSON, "Which option do you suggest?", NOW - 3 * HOUR)]}]}
    assert one([t], "t-subj0001", threads=threads)["verdict"] == bc.CLEARED
    revised = item("r-openitem01")
    revised["revisions"] = [{"at": NOW - 3 * HOUR + 300_000, "by": "Builder", "headline": "old"}]
    t2 = task("t-subj0001", reviews=[revised], notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    assert one([t2], "t-subj0001", threads=threads)["verdict"] == bc.CLEARED


@pytest.mark.parametrize("status,text", [
    ("todo", "Built the parser.\nBlocked: needs the key from the owner."),
    ("in-progress", "PR #4 merged. Waiting on the owner's key.")])
def test_a_claim_that_opens_a_later_sentence_is_read(status, text):
    t = task("t-subj0001", status, notes=[note(text)])
    r = one([t], "t-subj0001", prs={("owner/repo", 4): {"state": "MERGED", "mergedAt": "x"}})
    assert r is not None and r["verdict"] == bc.FLAGGED


def test_an_id_named_after_the_claim_sentence_is_could_not_judge():
    t = task("t-subj0001", notes=[note("Blocked on his decision. See r-elsewh001 for the options.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["the statement names r-elsewh001 outside the claim sentence; "
                             "whether it is the blocker is not guessed"]


def test_a_branch_named_after_a_task_is_read_as_that_task():
    t = task("t-subj01", reviews=[item("r-openitem01")],
             notes=[note("Pushed branch t-subj01-b. Blocked on r-openitem01.")])
    r = one([t], "t-subj01")
    assert r["verdict"] == bc.CLEARED and r["unjudged"] == []


# --- docs: never read (GET .../suggestions binds the doc on the server) -------------------

class NoDocReads(FakeSources):
    """Any read of a doc fails the test: the server's suggestions route binds
    the doc, which can write a stale copy over the file on disk."""
    def suggestions(self, ws, doc):
        raise AssertionError(f"read doc {doc}")


SUGGESTING_NOTE = ("Review done on the ride write-up (d-ridedoc1). "
                   "Waiting for the owner on three suggestions.")


def test_a_doc_named_in_the_claim_sentence_is_could_not_judge_and_not_read():
    t = task("t-subj0001", notes=[note("Waiting on the owner to accept the edits in d-ridedoc1.")])
    results, _ = bc.run([WS], NoDocReads({WS: [t]}), NOW, {WS: []})
    assert results[0]["verdict"] == bc.UNJUDGED
    assert results[0]["unjudged"] == ["names a doc; pending suggestions not read (d-ridedoc1)"]


def test_a_doc_named_outside_the_claim_sentence_is_could_not_judge_and_not_read():
    t = task("t-subj0001", "in-progress", notes=[note(SUGGESTING_NOTE)])
    results, _ = bc.run([WS], NoDocReads({WS: [t]}), NOW, {WS: []})
    assert results[0]["verdict"] == bc.UNJUDGED
    assert results[0]["unjudged"] == ["the statement names d-ridedoc1 outside the claim sentence; "
                                      "whether it is the blocker is not guessed"]


def test_a_linked_doc_is_not_read():
    t = task("t-subj0001", links=[{"kind": "doc", "docId": "d-ridedoc1"}],
             notes=[note("Waiting on the owner's review.")])
    results, _ = bc.run([WS], NoDocReads({WS: [t]}), NOW, {WS: []})
    assert results[0]["verdict"] == bc.UNJUDGED
    assert results[0]["unjudged"] == ["links a doc; pending suggestions not read (d-ridedoc1)"]
    assert not hasattr(bc.Sources, "suggestions")


# --- review round 4 ----------------------------------------------------------------------

UNPAIRED_NOTE = ("a quote mark in the claim sentence does not close in that sentence; "
                 "whether the claim is quoted is not guessed")


def test_a_quoted_claim_that_spans_sentences_is_could_not_judge_not_dropped():
    t = task("t-subj0001", notes=[note('He wrote "we are blocked on the vendor. Please hold." Shipped the fix.')])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED and r["unjudged"] == [QUOTED_ONLY_NOTE]


def test_a_claim_in_the_middle_of_a_quote_over_three_sentences_is_not_read_as_the_claim():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note('Bryan wrote "Done. Blocked on t-blkr0001. Will retry." Moving on.')])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED and r["evidence"] == []
    assert QUOTED_ONLY_NOTE in r["unjudged"]


def test_two_inch_marks_in_different_sentences_do_not_pair_and_drop_the_claim():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note('Printed the 6" proof. Blocked on t-blkr0001. The 8" proof is next.')])
    r = one([dep, t], "t-subj0001")
    assert r is not None and r["verdict"] == bc.FLAGGED
    assert r["evidence"] == ["named blocker task t-blkr0001 is done"]
    assert r["unjudged"] == [UNPAIRED_NOTE]


def test_text_outside_a_quote_that_spans_sentences_is_still_read():
    t = task("t-subj0001", notes=[note('Blocked on the owner, who wrote "ok. Go ahead." today.')])
    r = one([t], "t-subj0001")
    assert r is not None and r["verdict"] == bc.FLAGGED


def test_a_claim_sentence_inside_an_unclosed_quote_is_could_not_judge():
    t = task("t-subj0001", notes=[note('He wrote "we are blocked on the vendor. Shipped the fix.')])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED and r["unjudged"] == [UNPAIRED_NOTE]


def test_a_quote_mark_in_another_sentence_does_not_drop_the_claim():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note('Printed the 6" proof. Blocked on r-openitem01 until he picks. See "notes".')])
    r = one([t], "t-subj0001")
    assert r is not None and r["verdict"] == bc.CLEARED
    assert r["held"][0].startswith("open item r-openitem01")


def test_restating_the_claim_does_not_answer_a_tell_me_more():
    it = item("r-openitem01")
    it["infoRequests"] = [{"text": "Why this option?", "by": "Owner", "ts": NOW - 3 * HOUR, "threadId": "th9"}]
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - HOUR)])
    r = one([t], "t-subj0001", threads={"t-subj0001": [{"id": "th9", "status": "open", "comments": [comment(PERSON, "Why?", NOW - 3 * HOUR)]}]})
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("open item r-openitem01: a person asked for more")


def test_revising_another_item_does_not_answer_a_tell_me_more():
    asked = item("r-openitem01")
    asked["infoRequests"] = [{"text": "Why this option?", "by": "Owner", "ts": NOW - 3 * HOUR, "threadId": "th9"}]
    other = item("r-otheritm1")
    other["revisions"] = [{"at": NOW - HOUR, "by": "Builder", "headline": "old"}]
    t = task("t-subj0001", reviews=[asked, other], notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    assert one([t], "t-subj0001", threads={"t-subj0001": [{"id": "th9", "status": "open", "comments": [comment(PERSON, "Why?", NOW - 3 * HOUR)]}]})["verdict"] == bc.FLAGGED


def _threaded_ask():
    it = item("r-openitem01")
    it["infoRequests"] = [{"text": "Why this option?", "by": "Owner", "ts": NOW - 3 * HOUR, "threadId": "th9"}]
    reply = {"id": "th9", "status": "open", "comments": [
        comment(PERSON, "Why this option?", NOW - 3 * HOUR), comment(AGENT, "Because it is cheaper.", NOW - 2 * HOUR)]}
    return it, reply


def test_an_agent_reply_on_the_items_own_thread_answers_a_tell_me_more():
    it, reply = _threaded_ask()
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - HOUR)])
    assert one([t], "t-subj0001", threads={"t-subj0001": [reply]})["verdict"] == bc.CLEARED


def test_an_agent_reply_on_a_blocker_tasks_thread_is_read():
    it, reply = _threaded_ask()
    holder = task("t-hold0001", reviews=[it])
    t = task("t-subj0001", notes=[note("Waiting on t-hold0001.", NOW - 5 * HOUR)])
    assert one([holder, t], "t-subj0001", threads={"t-hold0001": [reply]})["verdict"] == bc.CLEARED
    t2 = task("t-subj0002", notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    assert one([holder, t2], "t-subj0002", threads={"t-hold0001": [reply]})["verdict"] == bc.CLEARED


def test_a_blocker_tasks_unreadable_threads_make_the_ask_could_not_judge():
    it, _ = _threaded_ask()
    holder = task("t-hold0001", reviews=[it])
    t = task("t-subj0001", notes=[note("Waiting on t-hold0001.", NOW - 5 * HOUR)])
    r = one([holder, t], "t-subj0001", fail={("threads", "t-hold0001")})
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["GET threads of t-hold0001: timed out"]


def test_a_branch_of_another_task_is_not_read_as_that_task():
    dep = task("t-blkr01", "done")
    t = task("t-subj0001", notes=[note("Blocked until branch t-blkr01-fx is reviewed.")])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["names task t-blkr01-fx, which is on no board read"]


def test_the_tasks_own_items_and_edges_named_outside_the_claim_are_not_could_not_judge():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("Filed r-openitem01 yesterday. Blocked on the owner.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED and r["unjudged"] == []
    dep = task("t-blkr0001", "in-progress", assignee="Other agent")
    t2 = task("t-subj0002", after=["t-blkr0001"], notes=[note("Rebased on t-blkr0001. Waiting on Bryan to approve it.")])
    r2 = one([dep, t2], "t-subj0002")
    assert r2["verdict"] == bc.FLAGGED and r2["unjudged"] == []


def test_an_id_outside_the_claim_does_not_cancel_a_weak_finding():
    dep = task("t-blkr0001", "in-progress", assignee="Other agent")
    t = task("t-subj0001", notes=[note("Waiting on t-blkr0001. See r-elsewh001.")])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("blocker task t-blkr0001 is agent work")
    assert r["unjudged"] and "r-elsewh001" in r["unjudged"][0]


def test_a_quoted_passage_that_spans_sentences_names_no_blocker():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note('Waiting on the owner. He said "we are blocked on t-blkr0001. Odd." today.')])
    r = one([dep, t], "t-subj0001")
    assert not any("t-blkr0001 is done" in e for e in r["evidence"])
    # Quoted, so not in the claim sentence; whether it is the blocker is not guessed.
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["the statement names t-blkr0001 outside the claim sentence; "
                             "whether it is the blocker is not guessed"]


# --- review round 5 ----------------------------------------------------------------------

def test_an_unthreaded_question_after_an_answered_threaded_one_is_not_pending():
    # The server's latestThreadedQuestion: only a question with a thread counts.
    it, reply = _threaded_ask()
    it["infoRequests"].append({"text": "And the date?", "by": "Owner", "ts": NOW - HOUR})
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - HOUR // 2)])
    assert one([t], "t-subj0001", threads={"t-subj0001": [reply]})["verdict"] == bc.CLEARED


def test_the_latest_threaded_question_is_taken_in_list_order():
    it, reply = _threaded_ask()
    # The answered question on th9 is listed last, so it is the latest,
    # though an unanswered one on th8 has the later ts.
    it["infoRequests"].insert(0, {"text": "Later?", "by": "Owner", "ts": NOW - HOUR, "threadId": "th8"})
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - HOUR // 2)])
    assert one([t], "t-subj0001", threads={"t-subj0001": [reply]})["verdict"] == bc.CLEARED


def test_a_question_whose_thread_was_not_read_is_could_not_judge():
    it, _ = _threaded_ask()
    t = task("t-subj0001", reviews=[it], notes=[note("Waiting on r-openitem01.", NOW - HOUR)])
    r = one([t], "t-subj0001", threads={"t-subj0001": []})
    assert r["verdict"] == bc.UNJUDGED
    assert r["unjudged"] == ["item r-openitem01: the person's question is on thread th9, "
                             "which is not among the threads read"]


def test_an_unclosed_quote_mark_does_not_hide_a_strong_finding():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note('Blocked on t-blkr0001, the 6" proof.')])
    r = one([dep, t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"] == ["named blocker task t-blkr0001 is done"]
    assert r["unjudged"] == [UNPAIRED_NOTE]


def test_an_unclosed_quote_mark_keeps_the_block_task_edges_in_the_claims():
    dep = task("t-blkr0001", assignee="Owner", assigneeKind="person")
    t = task("t-subj0001", after=["t-blkr0001"], notes=[note('Blocked on the 6" proof.')])
    r = one([dep, t], "t-subj0001")
    assert r["claims"][0] == "block_task: after t-blkr0001"
    assert r["verdict"] == bc.UNJUDGED and r["unjudged"] == [UNPAIRED_NOTE]


# --- an unread doc only matters when nothing else decides the row ----------------------

def test_a_held_row_with_an_unread_doc_stays_cleared_and_lists_the_note():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             links=[{"kind": "doc", "docId": "d-ridedoc1"}],
             notes=[note("Waiting on r-openitem01 and the edits in d-ridedoc1.")])
    src = NoDocReads({WS: [t]})
    results, errors = bc.run([WS], src, NOW, {WS: []})
    r = results[0]
    assert r["verdict"] == bc.CLEARED
    assert r["unjudged"] == ["names a doc; pending suggestions not read (d-ridedoc1)"]
    assert ("    not read: names a doc; pending suggestions not read (d-ridedoc1)"
            in bc.report(results, errors, 1, verbose=True).splitlines())


def test_a_strong_finding_flags_a_row_with_an_unread_doc():
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", links=[{"kind": "doc", "docId": "d-ridedoc1"}],
             notes=[note("Blocked on t-blkr0001.")])
    results, _ = bc.run([WS], NoDocReads({WS: [dep, t]}), NOW, {WS: []})
    r = {x["task"]: x for x in results}["t-subj0001"]
    assert r["verdict"] == bc.FLAGGED
    assert r["unjudged"] == ["links a doc; pending suggestions not read (d-ridedoc1)"]


def test_an_unread_doc_with_another_could_not_judge_note_stays_could_not_judge():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             links=[{"kind": "doc", "docId": "d-ridedoc1"}],
             notes=[note("Waiting on r-openitem01 and r-nowhere01.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED


def test_a_held_row_with_a_doc_named_outside_the_claim_stays_cleared():
    t = task("t-subj0001", reviews=[item("r-openitem01")],
             notes=[note("Edited d-ridedoc1. Waiting on r-openitem01.")])
    results, _ = bc.run([WS], NoDocReads({WS: [t]}), NOW, {WS: []})
    assert results[0]["verdict"] == bc.CLEARED
    assert results[0]["unjudged"] == ["the statement names d-ridedoc1 outside the claim sentence; "
                                      "whether it is the blocker is not guessed"]


# --- quoted-only claims are still judged; how a quote may be placed ---------------------

def test_a_strong_finding_still_flags_a_quoted_only_claim():
    p = task("t-pers0001", assignee="Owner", assigneeKind="person")
    t = task("t-subj0001", after=["t-pers0001"],
             reviews=[item("r-openitem01")],
             notes=[note('Edited the status comment to "Waiting on the owner".', NOW - 5 * HOUR)])
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(AGENT, "Here is the question.", NOW - 6 * HOUR),
        comment(PERSON, "Go ahead.", NOW - 3 * HOUR)]}]}
    r = one([p, t], "t-subj0001", threads=threads)
    assert r["verdict"] == bc.FLAGGED and r["evidence"]
    assert QUOTED_ONLY_NOTE in r["unjudged"]
    assert r["claims"][0] == "block_task: after t-pers0001"


@pytest.mark.parametrize("text", [
    'He wrote (\u201cwe are blocked on t-blkr0001. Please hold.\u201d) Shipped the fix.',
    'He wrote \u2014\u201cwe are blocked on t-blkr0001. Please hold.\u201d\u2014 Shipped the fix.',
    'He wrote ("we are blocked on t-blkr0001. Please hold.") Shipped the fix.',
    'He wrote [_"we are blocked on t-blkr0001. Please hold."_] Shipped the fix.',
    'He wrote \u2013"we are blocked on t-blkr0001. Please hold."\u2026 Shipped the fix.',
    'He wrote *"we are blocked on t-blkr0001. Please hold."* Shipped the fix.'])
def test_a_quote_across_sentences_after_a_bracket_dash_or_emphasis_is_a_quote(text):
    dep = task("t-blkr0001", "done")
    t = task("t-subj0001", notes=[note(text)])
    r = one([dep, t], "t-subj0001")
    assert r["evidence"] == [] and r["verdict"] == bc.UNJUDGED
    assert QUOTED_ONLY_NOTE in r["unjudged"] and UNPAIRED_NOTE not in r["unjudged"]


# --- false flags: ordering edges, paused goals, waits on outside parties ------------

def test_an_after_edge_to_open_agent_work_is_ordering_not_a_false_claim():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"],
                 notes=[note("Waits on t-prior0001.")]),
            task("t-prior0001", "in-progress")]
    r = one(rows, "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert any("after edge to open agent task t-prior0001" in b for b in r["backed"])


def test_an_after_edge_to_agent_work_still_flags_a_claim_that_waits_on_a_person():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"],
                 notes=[note("Waiting on Bryan to review the design.")]),
            task("t-prior0001", "in-progress")]
    assert one(rows, "t-subj0001")["verdict"] == bc.FLAGGED


def test_a_task_in_a_paused_goal_is_held_by_the_pause():
    rows = [task("t-subj0001", "todo", goal="g-paused0001", after=["t-prior0001"],
                 notes=[note("Waiting on Bryan to review the design.")]),
            task("t-prior0001", "in-progress")]
    r = one(rows, "t-subj0001", goals={WS: {"g-paused0001": {"status": "triage"}}})
    assert r["verdict"] == bc.CLEARED
    assert any("goal g-paused0001 is paused" in b for b in r["backed"])


def test_a_live_goal_does_not_hold_a_task():
    rows = [task("t-subj0001", "todo", notes=[note("Waiting on Bryan to review the design.")])]
    r = one(rows, "t-subj0001", goals={WS: {"g-goal00001": {"status": "todo"}}})
    assert r["verdict"] == bc.FLAGGED


def test_a_paused_goal_clears_a_task_even_when_the_named_blocker_is_gone():
    rows = [task("t-subj0001", "todo", goal="g-paused0001", notes=[note("Blocked on t-prior0001.")]),
            task("t-prior0001", "done")]
    r = one(rows, "t-subj0001", goals={WS: {"g-paused0001": {"status": "triage"}}})
    assert r["verdict"] == bc.CLEARED
    assert any("goal g-paused0001 is paused" in b for b in r["backed"])
    assert any("t-prior0001" in b and "set aside" in b for b in r["backed"])


def test_unreadable_goal_statuses_make_a_weak_finding_could_not_judge():
    rows = [task("t-subj0001", "todo", notes=[note("Waiting on Bryan to review the design.")])]
    r = one(rows, "t-subj0001", fail=[("goals", WS)])
    assert r["verdict"] == bc.UNJUDGED
    assert any("goal" in u for u in r["unjudged"])


@pytest.mark.parametrize("what", [
    "the vendor's reply to a support ticket; nothing yet",
    "a sibling agent confirming its service runs",
    "CI on the PR to finish",
    "the weekly usage threshold to reset",
    "Bryan making 10 or more spoken requests between restarts",
])
def test_a_declared_wait_on_a_peer_ci_threshold_or_outside_party_is_backed(what):
    rows = [task("t-subj0001", "in-progress", externalWait=wait(what))]
    r = one(rows, "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert any("declared wait" in b for b in r["backed"])


@pytest.mark.parametrize("what", [
    "Bryan's phone check of the live pages",
    "Bryan's review of every tool (open review item)",
    "Bryan to approve the design",
    "a reply from Bryan",
])
def test_a_declared_wait_that_asks_a_person_to_act_flags_without_an_open_item(what):
    rows = [task("t-subj0001", "in-progress", externalWait=wait(what))]
    assert one(rows, "t-subj0001")["verdict"] == bc.FLAGGED


def test_a_declared_wait_that_asks_a_person_is_held_by_an_open_item():
    rows = [task("t-subj0001", "in-progress", externalWait=wait("Bryan's review of the design"),
                 reviews=[item("r-open00001")])]
    assert one(rows, "t-subj0001")["verdict"] == bc.CLEARED


# --- review of the false-flag fix: six findings ---------------------------------------

@pytest.mark.parametrize("what", ["Bryan", "the owner to confirm", "Bryan's go-ahead"])
def test_a_declared_wait_that_names_a_person_asks_that_person(what):
    rows = [task("t-subj0001", "in-progress", externalWait=wait(what))]
    assert one(rows, "t-subj0001")["verdict"] == bc.FLAGGED


@pytest.mark.parametrize("what", ["Bryan using the map", "Bryan opening the app twice",
                                  "the user visiting the page"])
def test_a_wait_that_only_describes_a_persons_use_asks_nothing(what):
    rows = [task("t-subj0001", "in-progress", externalWait=wait(what))]
    assert one(rows, "t-subj0001")["verdict"] == bc.CLEARED


def test_an_after_edge_note_that_names_a_person_asks_that_person():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"],
                 notes=[note("Waiting on Bryan's go-ahead.")]),
            task("t-prior0001", "in-progress")]
    assert one(rows, "t-subj0001")["verdict"] == bc.FLAGGED


def test_an_unreadable_source_stays_could_not_judge_beside_a_backed_edge():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"],
                 notes=[note("Waits on t-prior0001 and PR #12.")]),
            task("t-prior0001", "in-progress")]
    r = one(rows, "t-subj0001", prs={("owner/repo", 12): bc.SourceError("gh: timed out")})
    assert r["verdict"] == bc.UNJUDGED


def test_a_backed_edge_does_not_hide_a_weak_finding_about_another_blocker():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"],
                 notes=[note("Waits on t-prior0001 and t-other0001.")]),
            task("t-prior0001", "in-progress"),
            task("t-other0001", "in-progress", assignee="Other agent")]
    r = one(rows, "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert any("t-other0001" in e for e in r["evidence"])


def test_a_bare_number_after_and_is_not_a_pr_unless_the_list_began_bare():
    t = task("t-subj0001", notes=[note("Waiting on PR #41 and 3 follow-up fixes.")])
    _, _, src = judge_all([t], prs={("owner/repo", 41): {"state": "OPEN"}})
    assert src.pr_calls == [("owner/repo", 41)]


def test_an_item_that_says_nothing_waits_on_it_holds_nothing_and_is_flagged():
    t = task("t-subj0001", reviews=[item("r-openitem01", detail="Nothing waits on this.")],
             notes=[note("Blocked on r-openitem01.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["held"] == []
    assert "says in its own text that nothing waits on it" in r["evidence"][0]


def test_a_weak_item_note_is_printed_in_the_report():
    t = task("t-subj0001", reviews=[item("r-openitem01", detail="Declining will not block deploy.")],
             notes=[note("Blocked on r-openitem01.")])
    results, errors, _ = judge_all([t])
    text = bc.report(list(results.values()), errors, 1, verbose=True)
    assert "note: open item r-openitem01 says in its own text that it will not block" in text


PAUSED = {WS: {"g-paused0001": {"status": "triage"}}}


def test_a_paused_goal_still_flags_a_person_who_commented_last():
    t = task("t-subj0001", goal="g-paused0001", reviews=[item("r-openitem01")],
             notes=[note("Waiting on r-openitem01.", NOW - 5 * HOUR)])
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(PERSON, "Can you answer this?", NOW - 3 * HOUR)]}]}
    r = one([t], "t-subj0001", threads=threads, goals=PAUSED)
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("a person commented last")


def test_a_paused_goal_still_flags_an_unanswered_ask_for_more():
    it = item("r-openitem01")
    it["infoRequests"] = [{"text": "What would it cost?", "by": "Owner", "ts": NOW - HOUR, "threadId": "th9"}]
    t = task("t-subj0001", goal="g-paused0001", reviews=[it],
             notes=[note("Waiting on r-openitem01.", NOW - 2 * HOUR)])
    threads = {"t-subj0001": [{"id": "th9", "status": "open", "comments": [comment(PERSON, "Why?", NOW - HOUR)]}]}
    r = one([t], "t-subj0001", threads=threads, goals=PAUSED)
    assert r["verdict"] == bc.FLAGGED


def test_goal_statuses_unreadable_do_not_touch_a_row_with_no_goal():
    t = task("t-subj0001", goal=None, reviews=[item("r-openitem01")],
             notes=[note("Waiting on r-openitem01.")])
    r = one([t], "t-subj0001", fail=[("goals", WS)])
    assert r["verdict"] == bc.CLEARED


def test_a_row_whose_judging_crashed_still_has_every_result_key():
    t = task("t-subj0001", notes=[note("Blocked on r-openitem01.")], reviews="not-a-list")
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.UNJUDGED
    assert r["weak_beside_held"] == [] and r["backed"] == []


def test_a_paused_goal_with_a_failed_read_is_could_not_judge_not_flagged():
    rows = [task("t-subj0001", "todo", goal="g-paused0001", notes=[note("Blocked on t-prior0001 and PR #12.")]),
            task("t-prior0001", "done")]
    r = one(rows, "t-subj0001", goals=PAUSED, prs={("owner/repo", 12): bc.SourceError("gh: timed out")})
    assert r["verdict"] == bc.UNJUDGED
    assert r["evidence"] == []
    assert any("goal g-paused0001 is paused, but a source could not be read" in u for u in r["unjudged"])


def test_a_finding_set_aside_by_a_paused_goal_prints_in_the_default_report():
    rows = [task("t-subj0001", "todo", goal="g-paused0001", notes=[note("Blocked on t-prior0001.")]),
            task("t-prior0001", "done")]
    results, errors, _ = judge_all(rows, goals=PAUSED)
    text = bc.report(list(results.values()), errors, 1, verbose=False)
    assert "set aside: named blocker task t-prior0001 is done" in text


def test_a_goal_missing_from_the_boards_goal_list_is_could_not_judge():
    rows = [task("t-subj0001", "todo", goal="g-gone000001", notes=[note("Waiting on Bryan to review the design.")])]
    r = one(rows, "t-subj0001", goals={WS: {"g-other00001": {"status": "todo"}}})
    assert r["verdict"] == bc.UNJUDGED
    assert any("g-gone000001 is not in the board's goal list" in u for u in r["unjudged"])


@pytest.mark.parametrize("what", ["CI on the user flow to finish", "a service that will notify you when green",
                                  "the owner of the repo to merge its release bot"])
def test_ordinary_words_for_a_person_are_not_an_ask(what):
    rows = [task("t-subj0001", "in-progress", externalWait=wait(what))]
    assert one(rows, "t-subj0001")["verdict"] == bc.CLEARED


def test_an_item_saying_nothing_waits_beside_a_held_pr_is_only_a_note():
    t = task("t-subj0001", reviews=[item("r-note00001", detail="Nothing waits on this.")],
             notes=[note("Blocked on PR #12.")])
    r = one([t], "t-subj0001", prs={("owner/repo", 12): {"state": "OPEN"}})
    assert r["verdict"] == bc.CLEARED
    assert any("nothing waits on it" in w for w in r["weak_beside_held"])


def test_a_plural_pr_list_takes_a_bare_number_after_a_hashed_one():
    t = task("t-subj0001", notes=[note("Blocked on PRs #7, 8.")])
    _, _, src = judge_all([t], prs={("owner/repo", 7): {"state": "OPEN"}, ("owner/repo", 8): {"state": "OPEN"}})
    assert sorted(src.pr_calls) == [("owner/repo", 7), ("owner/repo", 8)]


def test_a_note_under_a_paused_goal_still_prints_on_a_held_row():
    t = task("t-subj0001", goal="g-paused0001",
             reviews=[item("r-openitem01", detail="Declining will not block deploy.")],
             notes=[note("Blocked on r-openitem01.")])
    r = one([t], "t-subj0001", goals=PAUSED)
    assert r["weak_beside_held"] == ["open item r-openitem01 says in its own text that it will not block"]


def test_a_wait_on_a_persons_next_use_of_the_product_asks_nothing():
    rows = [task("t-subj0001", "in-progress",
                 externalWait=wait("Bryan's next solo huddle on prod, after the deploy; then I read its notes"))]
    assert one(rows, "t-subj0001")["verdict"] == bc.CLEARED


# --- third review round ------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "waiting on Bryan", "Bryan to confirm", "Bryan's go-ahead", "the owner to confirm the plan",
    "a reply from Bryan", "CI, then Bryan to approve", "stuck until the owner"])
def test_a_person_who_is_the_object_of_the_wait_is_asked(text):
    assert bc.asks_person(text)


@pytest.mark.parametrize("text", [
    "the vendor's answer to Bryan's email", "CI on Bryan's PR", "10 map requests from Bryan",
    "the code owner agent to merge", "Waiting on t-prior0001, which Bryan moved up",
    "Bryan making 10 or more spoken requests", "CI on the user flow to finish"])
def test_a_passing_mention_of_a_person_is_not_an_ask(text):
    assert not bc.asks_person(text)


def test_a_passing_mention_does_not_cost_a_valid_after_edge_its_backing():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"],
                 notes=[note("Waiting on t-prior0001, which Bryan moved up.")]),
            task("t-prior0001", "in-progress")]
    assert one(rows, "t-subj0001")["verdict"] == bc.CLEARED


@pytest.mark.parametrize("detail", ["Nothing else waits on this.", "Nothing else waits on it."])
def test_nothing_else_waits_is_only_a_note(detail):
    t = task("t-subj0001", reviews=[item("r-openitem01", detail=detail)],
             notes=[note("Blocked on r-openitem01.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.CLEARED
    assert r["held"] and r["weak_beside_held"]


def test_a_named_item_saying_nothing_waits_is_flagged_even_beside_a_held_pr():
    t = task("t-subj0001", reviews=[item("r-note00001", detail="Nothing waits on this.")],
             notes=[note("Blocked on PR #12 and r-note00001.")])
    r = one([t], "t-subj0001", prs={("owner/repo", 12): {"state": "OPEN"}})
    assert r["verdict"] == bc.FLAGGED
    assert "nothing waits on it" in r["evidence"][0]


@pytest.mark.parametrize("text,want", [
    ("PRs #7 and 8", [7, 8]), ("PRs #7, 8", [7, 8]), ("PR 7/8", [7, 8]), ("PRs 7, 8 and 9", [7, 8, 9]),
    ("PR #41 and 3 follow-up fixes", [41]), ("PR #41, 3 more tickets", [41]),
    ("PR #7 and PR #8", [7, 8])])
def test_pr_lists_read_every_number_unless_a_noun_follows(text, want):
    assert [n for _, n in bc.pr_refs(text, ["owner/repo"])] == want


def test_a_paused_goal_still_prints_what_it_set_aside_on_a_flagged_row():
    t = task("t-subj0001", goal="g-paused0001", notes=[note("Blocked on t-prior0001.", NOW - 5 * HOUR)])
    rows = [t, task("t-prior0001", "done")]
    threads = {"t-subj0001": [{"id": "th1", "status": "open", "comments": [
        comment(PERSON, "Can you answer this?", NOW - 3 * HOUR)]}]}
    results, errors, _ = judge_all(rows, threads=threads, goals=PAUSED)
    r = results["t-subj0001"]
    assert r["verdict"] == bc.FLAGGED
    text = bc.report(list(results.values()), errors, 1, verbose=False)
    assert "set aside by the paused goal: named blocker task t-prior0001 is done" in text


def test_an_edge_onto_a_task_whose_only_item_says_nothing_waits_is_queue_order():
    rows = [task("t-subj0001", "todo", after=["t-prior0001"]),
            task("t-prior0001", "in-progress", reviews=[item("r-openitem01", detail="Nothing waits on this.")])]
    assert one(rows, "t-subj0001") is None


def test_a_wording_doubt_does_not_cancel_a_paused_goal():
    rows = [task("t-subj0001", "todo", goal="g-paused0001",
                 notes=[note('Edited the status to "Waiting on the owner".')])]
    r = one(rows, "t-subj0001", goals=PAUSED)
    assert r["verdict"] == bc.CLEARED
    assert any("not guessed" in b for b in r["backed"])
