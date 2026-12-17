"""Tests for scripts/blocked_claim_check.py.

Run: uv run --with pytest python -m pytest scripts/test_blocked_claim_check.py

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
sys.path.insert(0, str(HERE))
import blocked_claim_check as bc  # noqa: E402

NOW = 1_800_000_000_000          # a fixed clock, in ms
HOUR = 3_600_000
WS = "w-board001"
AGENT = {"id": "agent-builder", "name": "Builder", "kind": "known"}
PERSON = {"id": "user-owner01", "name": "Owner", "kind": "known"}


def task(tid, status="todo", **kw):
    row = {"id": tid, "workspaceId": WS, "title": f"title of {tid}", "assignee": "Builder",
           "assigneeKind": "agent", "ownerKind": "agent", "goal": "g-goal00001", "order": 1,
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
    def __init__(self, boards, threads=None, prs=None, linked=None, fail=()):
        self.boards, self._threads, self._prs = boards, threads or {}, prs or {}
        self._linked, self.fail = linked or {}, set(fail)
        self.pr_calls = []

    def tasks(self, ws):
        if ("board", ws) in self.fail:
            raise bc.SourceError(f"GET /workspaces/{ws}/tasks: connection refused")
        return self.boards[ws]

    def threads(self, ws, tid):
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


def test_a_negated_or_quoted_wait_is_not_a_claim():
    t1 = task("t-subj0001", notes=[note("The fix shipped, so nothing is blocked now.")])
    t2 = task("t-subj0002", notes=[note('Edited the status comment to "Waiting on the owner".')])
    got, _, _ = judge_all([t1, t2])
    assert got == {}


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
    dep = task("t-blkr0001", assignee="Owner", assigneeKind="person", ownerKind="person")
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
    t = task("t-subj0001", reviews=[item("r-withdrawn", withdrawn_at=NOW - 3 * HOUR)],
             notes=[note("Waits on r-withdrawn.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"][0].startswith("named item r-withdrawn was withdrawn")


def test_a_wait_that_names_nothing_a_person_holds_is_flagged():
    t = task("t-subj0001", "in-progress", externalWait=wait("the next CI failure"))
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"] == ["the claim names no open item, person-owned task, open PR or open "
                             "thread, and the task has no open item for a person"]


def test_a_claim_on_agent_work_alone_is_flagged():
    dep = task("t-blkr0001", "in-progress", assignee="Other agent")
    t = task("t-subj0001", after=["t-blkr0001"], notes=[note("Waits on t-blkr0001.")])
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


def test_the_baton_case_an_option_that_lets_the_agent_prep_first_is_flagged():
    baton = task("t-batn0001", reviews=[item("r-batonitem", options=[
        ("Prep, you upload", "I stage the files locally; you upload them."),
        ("Wait", "Nothing happens until you do it all.")])])
    t = task("t-subj0001", after=["t-batn0001"], notes=[note("Blocked on the docs baton.")])
    r = one([baton, t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert any('offers option "Prep, you upload"' in e for e in r["evidence"])


def test_an_item_whose_own_text_says_nothing_waits_on_it_is_flagged():
    t = task("t-subj0001", reviews=[item("r-openitem01", detail="Keep or discard? Nothing waits on this.")],
             notes=[note("Blocked on r-openitem01.")])
    r = one([t], "t-subj0001")
    assert r["verdict"] == bc.FLAGGED
    assert r["evidence"] == ["open item r-openitem01 says in its own text that nothing waits on it"]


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
    broken = task("t-subj0001", reviews=[{"id": "r-badshape1"}], notes=[note("Waits on r-badshape1.")])
    fine = task("t-subj0002", "in-progress", externalWait=wait("the next CI run"))
    got, _, _ = judge_all([broken, fine])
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
    out = subprocess.run([sys.executable, str(HERE / "blocked_claim_check.py"), "--registry", str(reg)],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 2
    assert out.stdout.startswith("COULD NOT RUN:") and "board_server_url" in out.stdout
    assert "Traceback" not in out.stderr


@pytest.mark.parametrize("verdicts,errors,code", [
    ([bc.CLEARED], {}, 0), ([bc.CLEARED, bc.FLAGGED, bc.UNJUDGED], {}, 1),
    ([bc.CLEARED, bc.UNJUDGED], {}, 3), ([], {"w-x": "down"}, 3)])
def test_exit_code_separates_flagged_from_could_not_judge(verdicts, errors, code):
    assert bc.exit_code([{"verdict": v} for v in verdicts], errors) == code
