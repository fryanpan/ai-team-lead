#!/usr/bin/env python3
"""Flag false "blocked" claims on the fleet's workspaces boards. Zero LLM turns.

A rule already says an agent must not call its work blocked before it is. Nothing
checked it, and a check that reads the agent's own words can be satisfied by
writing the right words. So this one judges each claim from evidence the agent
did not write: the state of the review items and tasks the claim names, who
spoke last on the task's threads, and the state of named pull requests on
GitHub.

A real block: the named blocker is something only a person can supply, AND no
part of the work can go ahead without it.

Where a claim comes from (latest statement only; a later statement supersedes it):
  - `after` edges to open tasks (block_task)
  - an unexpired `externalWait` (declare_wait)
  - the task's latest status note, transition note or agent thread comment,
    when it says blocked or waiting

Each task with a claim gets one of three verdicts:
  FLAGGED          evidence says the claim is false or stale
  CLEARED          the blocker is an open item a person holds, and nothing
                   says part of the work could go ahead; or it is backed:
                   a queue-order edge onto open agent work, a paused goal
                   (findings it sets aside print in the default report), or
                   a declared wait on a peer, CI or an outside party. Other
                   cleared rows and their backing print only with --verbose.
  COULD NOT JUDGE  a source needed for the verdict could not be read or the
                   blocker could not be resolved. Printed loudly; never
                   counted as cleared.

Usage:
  blocked_claim_check.py [--server URL] [--board WS_ID ...] [--json] [--verbose]

Board ids come from `workspace_id` in registry.yaml. The server address comes
from `board_server_url` in the `local:` block, or from --server.

Exit: 0 no flags and nothing unjudged, 1 at least one flag, 3 no flags but
something could not be judged, 2 could not run.
"""
import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import local_config  # noqa: E402

FLAGGED, CLEARED, UNJUDGED = "flagged", "cleared", "could-not-judge"

# --- claim text ---------------------------------------------------------------

# Removed before the claim pattern runs, so "nothing is blocked" is not a claim.
NEGATION = re.compile(
    r"\b(?:not|no longer|never|nothing(?: is)?|isn't|is not)\s+(?:\w+\s+)?"
    r"(?:blocked|blocking|stuck|waiting)\b"
    r"|\bunblock\w*|\bno blockers?\b|\bblockers? (?:cleared|gone|removed|lifted)\b"
    r"|\bnothing (?:waits|blocks)\b",
    re.I)
CLAIM = re.compile(
    r"\bblocked (?:on|by|until|behind)\b|\b(?:is|are|stays|remains|still|now) blocked\b"
    r"|^\W*blocked\b|\bblocker(?: is|:)"
    r"|\bwaiting (?:on|for)\b|\bwaits (?:on|for)\b"
    r"|\bstuck (?:on|behind|until)\b"
    r"|\bcan(?:not|'t|\u2019t) (?:proceed|continue|start|go on|move on)\b",
    re.I)
# On a row someone is working, narration often mentions a wait in passing
# ("the memory check waits for a phone run"). There a claim must be about the
# row itself, or open the statement.
SELF_CLAIM = re.compile(
    r"^\W*(?:blocked|waiting|waits|parked|stuck)\b"
    r"|\b(?:this|the) (?:task|row|ticket|goal|work)\b[^.]{0,20}?\b"
    r"(?:is |stays |remains )?(?:still )?(?:blocked|waiting|waits|stuck)\b",
    re.I)

# A board id is random letters, digits, _ and -, so it carries a digit or a
# capital. That keeps a hyphenated word such as "t-shirt-art" out.
REVIEW_ID = re.compile(r"(?<![\w-])r-(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{8,}(?![\w-])")
DOC_ID = re.compile(r"(?<![\w-])d-(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{8,}(?![\w-])")
TASK_ID = re.compile(r"(?<![\w-])t-(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{8,}(?![\w-])")
PR_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
# Only "PR #n" or "pull request #n": a bare #n is as often an issue or a step.
PR_REF = re.compile(r"\b(?:PRs?|pull requests?)\s*#?(\d+)\b", re.I)
# "PRs #7 and #8", "PRs 7, 8", "#3/#4". A number after the first needs "#" or
# "PR", unless no noun follows it: otherwise
# "PR #41 and 3 follow-up fixes" would name PR 3.
PR_HEAD = re.compile(r"\b(PRs?|pull requests?)\s*(#?)(\d+)\b", re.I)
# A bare number followed by a noun ("3 follow-up fixes") is a count, not a PR.
PR_NOUN = re.compile(
    r"\s+(?:follow-?ups?|fix(?:es)?|issues?|tasks?|tickets?|items?|steps?|times?|more|other|further"
    r"|small|new|extra|additional|minor|major|\w+-\w+|(?:failures?|tests?|bugs?|commits?|files?"
    r"|lines?|checks?|reviews?|comments?))\b", re.I)
PR_NEXT = re.compile(r"\s*(?:,|/|&|and|or)\s*(#|PRs?\s*#?)?(\d+)\b", re.I)

# An open item whose own text says nothing waits on it cannot be a blocker.
# Plain: the item holds nothing. Soft: it says a choice will not block, which
# can still leave a person to answer, so it is only noted.
# "Nothing else waits on it" usually means one thing does, so it is only a note.
NOTHING_WAITS = re.compile(r"\bnothing waits on (?:this|it)\b|\bblocks nothing\b", re.I)
SAYS_NONBLOCKING = re.compile(
    r"\bnothing else waits on (?:this|it)\b"
    r"|\b(?:does not|doesn't|won't|will not) block\b|\bnot blocking\b", re.I)
# An option that splits the work so the agent does a part first ("prep, you
# upload"). It needs both halves in one option: an agent part and a person
# part. Heuristic: the evidence line says so.
AGENT_PART = re.compile(
    r"\bprep\b|\bI(?:'ll| will)? (?:prep|prepare|draft|build|stage|write|do)\b", re.I)
PERSON_PART = re.compile(r"\byou (?:upload|send|post|click|press|run|sign)\b", re.I)


# A claim that waits on a person to act: the person's name, then an action word
# within a few words ("Bryan's review", "Bryan to approve"), or the action then
# "by"/"from" the person ("a reply from Bryan"). Waiting on a person's ordinary
# use ("Bryan making 10 requests") names no action and is not an ask.
PERSON = r"(?:Bryan|Owner|the owner|the user|you)"
ACTION = (r"(?:review|check|test|decid|decision|approv|answer|repl(?:y|ie)|pick|sign|send)\w*")
ASKS_PERSON = re.compile(
    rf"\b{PERSON}(?:['\u2019]s)?\b(?:\W+\w+){{0,5}}?\W+{ACTION}\b"
    rf"|\b{ACTION}(?:\W+\w+){{0,3}}?\W+(?:by|from)\s+{PERSON}\b",
    re.I)


PERSON_MENTION = re.compile(rf"\b{PERSON}\b(?![/\w-])(?:['\u2019]s)?", re.I)
# A person's ordinary use of the product, directly after the name.
USAGE_AFTER = re.compile(
    r"\W*(?:(?:mak(?:e|es|ing)|us(?:e|es|ing)|open(?:s|ing)?|visit(?:s|ing)?)\b"
    r"|(?<=s)\s*(?:next|own|first|second)\s+\w+\s+(?:session|huddle|run|visit|use)\b)", re.I)
# Where a name is the object of a wait: it opens its clause, or follows a
# word that waits ("waiting on", "until", "needs").
CLAUSE_START = re.compile(r"(?:^|[,;:(]|\b(?:and|or|then)\b)\W*$", re.I)
WAIT_OBJECT = re.compile(
    r"\b(?:wait(?:s|ing)?|awaiting|blocked|stuck|pending|until|needs?|requires?)\s+(?:on\s+|for\s+)?$", re.I)
PERSON_TO_ACT = re.compile(r"\s*(?:to\b|$|[,.;:)])", re.I)


def asks_person(text):
    """Whether the text asks a person (Bryan, the owner, the user, you) to act.

    The person must be the object of the wait: named first in the wait, or
    right after a word that waits. A passing mention ("CI on Bryan's PR",
    "a reply to Bryan's email", "which Bryan moved up") asks nothing, and
    neither does a person's ordinary use ("Bryan using the map").
    """
    text = text or ""
    if ASKS_PERSON.search(text):
        return True
    for m in PERSON_MENTION.finditer(text):
        if USAGE_AFTER.match(text, m.end()):
            continue
        before = text[:m.start()]
        is_bryan = m.group(0).lower().startswith("bryan")
        if WAIT_OBJECT.search(before):
            return True
        # "the owner of the repo" and "the user flow" name no ask: a name
        # other than Bryan's asks only when nothing follows it, or "to" does.
        if CLAUSE_START.search(before) and (is_bryan or PERSON_TO_ACT.match(text, m.end())):
            return True
    return False


# A goal row's status "triage" is how the board marks a goal as paused: its
# work is proposed, not scheduled. Read from GET /workspaces/<ws>?format=json.
PAUSED_GOAL_STATUSES = ("triage",)


QUOTED = re.compile(r"\"[^\"\n]{0,200}\"|\u201c[^\u201d\n]{0,200}\u201d")


def strip_negations(text):
    """The claim-bearing words: negations and quoted text removed."""
    return NEGATION.sub(" ", QUOTED.sub(" ", text or ""))


SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")


QUOTE_MARK = re.compile("[\"\u201c\u201d]")
# Where a straight " may sit to open or close a quote across sentences.
QUOTE_BEFORE = ":([*_\u2014\u2013"
QUOTE_AFTER = ".,;:!?)]}'\u2019-*_\u2026\u2014\u2013"


def _sentences(text):
    """Each sentence of `text` as (unquoted text, whether a quote mark in it
    is unpaired), quotes found on the whole text.

    A quote that closes inside its sentence is removed there first, so a lone
    mark (6" proof) cannot pair with a quote in another sentence. The marks
    left over are paired in order across sentence breaks; the text inside
    each pair is removed, from every sentence it covers. If they do not pair
    (an odd count, or a curly close before its open), no pairing is guessed:
    each sentence from the first leftover mark to the last is unpaired.
    """
    text = text or ""
    spans, pos = [], 0
    for m in SENTENCE.finditer(text):
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    masked = [False] * len(text)
    for a, b in spans:
        for q in QUOTED.finditer(text, a, b):
            masked[q.start():q.end()] = [True] * (q.end() - q.start())
    left = [m for m in QUOTE_MARK.finditer(text) if not masked[m.start()]]
    def opens(m):
        return m.start() == 0 or text[m.start() - 1].isspace() or text[m.start() - 1] in QUOTE_BEFORE

    def closes(m):
        return m.end() == len(text) or text[m.end()].isspace() or text[m.end()] in QUOTE_AFTER

    def pair(o, c):
        # Curly marks carry their direction. A straight pair across a
        # sentence break is a quote only if it is placed like one: two inch
        # marks (6" ... 8") are not.
        if o.group() + c.group() == "\u201c\u201d":
            return True
        return o.group() + c.group() == '""' and opens(o) and closes(c)

    pairs = len(left) % 2 == 0 and all(pair(o, c) for o, c in zip(left[::2], left[1::2]))
    unpaired = None
    if pairs:
        for o, c in zip(left[::2], left[1::2]):
            masked[o.start():c.end()] = [True] * (c.end() - o.start())
    elif left:
        unpaired = (left[0].start(), left[-1].end())
    out = []
    for a, b in spans:
        unquoted = "".join(" " if masked[i] else text[i] for i in range(a, b))
        out.append((unquoted, unpaired is not None and a < unpaired[1] and unpaired[0] < b))
    return out


def _claiming(text):
    """The claim sentences, unquoted, as (sentence, whether a quote mark in it is unpaired)."""
    return [(u, odd) for u, odd in _sentences(text) if CLAIM.search(strip_negations(u))]


def claim_sentences(text):
    """The sentences of a statement that make the claim.

    A blocker is named in the sentence that claims the block. Other sentences
    mention finished work ("PR #16 merged"), which is not the blocker.
    """
    return " ".join(u for u, _ in _claiming(text))


def quote_unpaired(text):
    """Whether a claim sentence has a quote mark that pairs with nothing.
    The claim may be inside a quote, or the mark may be an inch mark; which
    one is not guessed."""
    return any(odd for _, odd in _claiming(text))


# Triage means nobody has agreed the row is work yet, and a row parked there
# is parked by decision. A claim is judged on rows that are work.
CLAIM_STATUSES = ("todo", "in-progress")


def reaches_person(dep, index, now, depth=0):
    """Whether an open blocker task is held by a person, directly or one link down."""
    if is_person_task(dep) or any(item_holds(r) for r in dep.get("reviews") or []):
        return True
    if depth >= 1:
        return False
    return any(a in index.task and is_open_task(index.task[a])
               and reaches_person(index.task[a], index, now, depth + 1)
               for a in dep.get("after") or [])


def raw_claim(text, status):
    """is_claim with no quote handling: whether any sentence would make the
    claim if nothing in it were quoted."""
    for sentence in SENTENCE.split(text or ""):
        t = NEGATION.sub(" ", sentence)
        if CLAIM.search(t) and (status != "in-progress" or SELF_CLAIM.search(t)):
            return True
    return False


def is_claim(text, status):
    """Whether any one sentence makes the claim. Per sentence, so the patterns
    anchored at ^ match a claim that opens a later sentence."""
    for sentence, _ in _claiming(text):
        if status != "in-progress" or SELF_CLAIM.search(strip_negations(sentence)):
            return True
    return False


# --- registry ------------------------------------------------------------------

def parse_registry(text):
    """{workspace_id: [repo, ...]} for every project with a workspace_id.

    The same minimal line parse as the other registry readers: no PyYAML.
    """
    projects, current = {}, None
    in_projects = False
    for line in text.splitlines():
        if re.match(r"^projects:\s*(#.*)?$", line):
            in_projects = True
            continue
        if in_projects and line and not line.startswith(" ") and not line.startswith("#"):
            in_projects = False
        if not in_projects:
            continue
        m = re.match(r"^  ([A-Za-z0-9][\w-]*):\s*(#.*)?$", line)
        if m:
            current = projects.setdefault(m.group(1), {})
            continue
        m = re.match(r"^    ([a-z_]+):\s*(.*)$", line)
        if m and current is not None:
            value = re.split(r"\s+#", m.group(2), maxsplit=1)[0].strip().strip("'\"")
            if value and not value.startswith("#"):
                current[m.group(1)] = value
    boards = {}
    for fields in projects.values():
        ws = fields.get("workspace_id")
        if not ws:
            continue
        repos = boards.setdefault(ws, [])
        if fields.get("repo") and fields["repo"] not in repos:
            repos.append(fields["repo"])
    return boards


# --- sources -------------------------------------------------------------------

class SourceError(Exception):
    pass


class Sources:
    """Reads the board server and GitHub. Tests replace this with a fake."""

    def __init__(self, server, timeout=30):
        self.server = server.rstrip("/")
        self.timeout = timeout
        self._pr = {}

    def _get(self, path, missing_ok=False):
        """The JSON answer, or None for a 404 when missing_ok."""
        try:
            with urllib.request.urlopen(self.server + path, timeout=self.timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            if missing_ok and e.code == 404:
                return None
            raise SourceError(f"GET {path}: {e}")
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise SourceError(f"GET {path}: {e}")
        try:
            return json.loads(body)
        except ValueError:
            raise SourceError(f"GET {path}: answer is not JSON")

    def tasks(self, ws):
        d = self._get(f"/workspaces/{ws}/tasks?format=json&includeArchived=true")
        if not isinstance(d, dict) or not isinstance(d.get("tasks"), list):
            raise SourceError(f"board {ws}: no tasks list in the answer")
        return d["tasks"]

    def goals(self, ws):
        """Goal id -> its summary row (status, archivedAt), from the board read."""
        d = self._get(f"/workspaces/{ws}?format=json")
        rows = d.get("goalSummary") if isinstance(d, dict) else None
        if not isinstance(rows, list):
            raise SourceError(f"board {ws}: no goalSummary in the answer")
        return {g["id"]: g for g in rows if isinstance(g, dict) and g.get("id")}

    def threads(self, ws, task_id):
        doc = urllib.parse.quote("task:" + task_id, safe="")
        # The body doc is created on first write, so a task nobody has
        # commented on answers 404: that is "no threads", not a failed read.
        d = self._get(f"/workspaces/{ws}/docs/{doc}/threads", missing_ok=True)
        if d is None:
            return []
        if not isinstance(d, dict) or not isinstance(d.get("threads"), list):
            raise SourceError(f"threads of {task_id}: no threads list in the answer")
        return d["threads"]

    def thread(self, ws, doc_id, thread_id):
        doc = urllib.parse.quote(doc_id, safe="")
        d = self._get(f"/workspaces/{ws}/docs/{doc}/threads/{urllib.parse.quote(thread_id, safe='')}")
        th = d.get("thread") if isinstance(d, dict) else None
        if not isinstance(th, dict):
            raise SourceError(f"thread {thread_id}: no thread in the answer")
        return th

    def pr(self, repo, number):
        key = (repo, number)
        if key not in self._pr:
            try:
                out = subprocess.run(
                    ["gh", "pr", "view", str(number), "--repo", repo, "--json",
                     "state,mergedAt,closedAt,reviewDecision"],
                    capture_output=True, text=True, timeout=self.timeout)
            except (OSError, subprocess.TimeoutExpired) as e:
                self._pr[key] = SourceError(f"gh pr view {repo}#{number}: {e}")
            else:
                if out.returncode != 0:
                    self._pr[key] = SourceError(
                        f"gh pr view {repo}#{number}: {out.stderr.strip()[:200]}")
                else:
                    try:
                        self._pr[key] = json.loads(out.stdout)
                    except ValueError:
                        self._pr[key] = SourceError(f"gh pr view {repo}#{number}: not JSON")
        v = self._pr[key]
        if isinstance(v, SourceError):
            raise v
        return v


# --- helpers over task rows ---------------------------------------------------------

def is_open_task(t):
    return t.get("status") != "done" and t.get("archivedAt") is None


def review_open(item):
    return not item.get("answer") and not (item.get("review") or {}).get("withdrawnAt")


def item_holds(item):
    """An open item whose own text does not say nothing waits on it."""
    return review_open(item) and not NOTHING_WAITS.search((item.get("review") or {}).get("detail") or "")


def is_person_task(t):
    return (t.get("assigneeKind") == "person"
            or str(t.get("assignee") or "").strip().lower() == "human")


def is_person_author(author):
    """The server's classifyActor: agent by kind, id or name, else a person.

    An author with no kind is an agent; any other kind (known, anon, person)
    is a person unless its id or name marks an agent.
    """
    if not isinstance(author, dict):
        return False
    kind = str(author.get("kind") or "").lower()
    aid = str(author.get("id") or "")
    if kind == "agent" or aid == "known-agent" or aid.startswith("agent-") or author.get("name") == "Agent":
        return False
    if kind == "person":
        return True
    return bool(kind)


def item_times(item):
    """When an agent filed or revised a review item: both are its replies."""
    out = [item.get("createdAt") or 0]
    out += [(rv.get("at") or 0) for rv in item.get("revisions") or [] if isinstance(rv, dict)]
    return out


def pending_question(item):
    """The person's latest "tell me more" on this item, unless a revision of
    this item answers it. Mirrors the server's reviewItemState: the question
    is the last one in the list that has a thread (latestThreadedQuestion),
    and a revision on that thread, or any revision after it, answers it.
    Nothing on another item and no restated claim counts as an answer."""
    reqs = [q for q in item.get("infoRequests") or [] if isinstance(q, dict) and q.get("threadId")]
    if not reqs:
        return None
    q = reqs[-1]
    revs = [rv for rv in item.get("revisions") or [] if isinstance(rv, dict)]
    rev = revs[-1] if revs else None
    if rev and (rev.get("threadId") == q.get("threadId")
                or (rev.get("at") or 0) > ts_of(q)):
        return None
    return q


def replied_on_thread(q, threads):
    """Whether an agent commented on the question's own thread after it, or
    None when that thread is not among `threads`."""
    found = None
    for th in threads or []:
        if th.get("id") == q.get("threadId"):
            found = False
            if any(not is_person_author(c.get("author")) and ts_of(c) > ts_of(q)
                   for c in th.get("comments") or []):
                return True
    return found


def thread_open(th):
    return th.get("status") in (None, "open")


def ts_of(x):
    return (x.get("ts") if isinstance(x, dict) else None) or 0


def fmt_ts(ms):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000)) if ms else "?"


def statements(task, threads):
    """Agent-side statements on the task, oldest first: (ts, source, text)."""
    out = []
    for n in task.get("notes") or []:
        if n.get("kind") == "status" and n.get("text"):
            out.append((n.get("ts") or 0, "status note", n["text"]))
    for tr in task.get("transitions") or []:
        # A person moving the row and leaving a note is not the agent's claim.
        if tr.get("note") and not is_person_author(tr.get("by")):
            out.append((tr.get("ts") or 0, f"transition to {tr.get('to')}", tr["note"]))
    for th in threads or []:
        if not thread_open(th):
            continue
        for c in th.get("comments") or []:
            if not is_person_author(c.get("author")) and c.get("text"):
                out.append((c.get("ts") or 0, "thread comment", c["text"]))
    out.sort(key=lambda s: s[0])
    return out


def last_person_comment(threads):
    best = None
    for th in threads or []:
        if not thread_open(th):
            continue
        for c in th.get("comments") or []:
            if is_person_author(c.get("author")) and (best is None or ts_of(c) > ts_of(best)):
                best = c
    return best


def pr_refs(text, repos):
    """[(repo or None, number)]. "PR #n" is resolved only when the board has one repo."""
    refs = [(r, int(n)) for r, n in PR_URL.findall(text)]
    stripped = PR_URL.sub(" ", text)
    nums = []
    for m in PR_HEAD.finditer(stripped):
        nums.append(m.group(3))
        pos = m.end()
        while True:
            nxt = PR_NEXT.match(stripped, pos)
            if not nxt or not (nxt.group(1) or not PR_NOUN.match(stripped, nxt.end())):
                break
            nums.append(nxt.group(2))
            pos = nxt.end()
    for num in nums:
        n = int(num)
        refs.append((repos[0] if len(repos) == 1 else None, n))
    seen, out = set(), []
    for ref in refs:
        if ref not in seen:
            seen.add(ref)
            out.append(ref)
    return out


# --- the judge --------------------------------------------------------------------

class Index:
    """Every task and review item on every board read, by id."""

    def __init__(self, boards):
        self.boards = list(boards)
        self.board_of = {}
        self.threads = {}  # task id -> threads, fetched on demand
        self.goals = {}  # board id -> {goal id -> summary row}
        self.goal_errors = {}  # board id -> why its goals could not be read
        self.task = {}
        self.review = {}
        for ws, rows in boards.items():
            for t in rows:
                if not isinstance(t, dict) or not t.get("id"):
                    continue
                self.task[t["id"]] = t
                self.board_of[t["id"]] = ws
                for r in t.get("reviews") or []:
                    if isinstance(r, dict) and r.get("id"):
                        self.review[r["id"]] = (r, t)


def find_claim(task, threads, now):
    """(kind, ts, source, text) of the task's standing claim, or None."""
    wait = task.get("externalWait")
    st = statements(task, threads)
    if wait and (wait.get("until") or 0) > now:
        declared = wait.get("declaredAt") or wait.get("since") or 0
        # A statement made after the wait was declared is the agent's later word.
        if not st or declared >= st[-1][0]:
            return ("declared wait", declared,
                    f"declare_wait by {wait.get('by', '?')}, until {fmt_ts(wait.get('until'))}",
                    wait.get("what") or "")
    if st:
        ts, source, text = st[-1]
        if is_claim(text, task.get("status")):
            return ("statement", ts, source, text)
        # Quote handling must never make a row disappear: a claim found only
        # in quoted text is kept, to be marked could-not-judge.
        if raw_claim(text, task.get("status")):
            return ("quoted statement", ts, source, text)
    return None


def judge(task, ws, index, sources, repos, now, threads, threads_error):
    """Return a result dict, or None when the task makes no blocked claim.

    Two kinds of finding against a claim. STRONG: either `stale` (the named
    blocker is already gone: answered, withdrawn, merged, done, or an item
    saying nothing waits on it) or `waiting` (a person is waiting on the
    agent); any one flags the task. A paused goal sets aside only `stale`. WEAK: the blocker is not something a person
    holds (agent work, CI, nothing named); these flag only when no named
    blocker is held by a person, because an agent-work edge beside an open ask
    to a person is the plan's order, not a false claim.
    """
    if task.get("status") not in CLAIM_STATUSES:
        return None
    res = {"board": ws, "task": task["id"], "title": task.get("title", ""),
           "status": task.get("status"), "assignee": task.get("assignee", ""),
           "claims": [], "evidence": [], "held": [], "backed": [], "unjudged": [],
           "set_aside": []}
    if threads_error:
        # The latest statement may be in the threads, so no claim can be
        # judged, or ruled out, without them.
        res["unjudged"].append(f"task threads unreadable: {threads_error}")
        res["verdict"] = UNJUDGED
        res["weak_beside_held"] = []
        return res
    after = [a for a in task.get("after") or [] if isinstance(a, str)]
    missing_after = [a for a in after if a not in index.task]
    open_after = [a for a in after if a in index.task and is_open_task(index.task[a])]
    claim = find_claim(task, threads, now)
    # An edge onto agent work, with nothing said, is a plan's order: the board
    # draws the row blocked, but nobody claimed a person holds it up. An edge
    # onto a task no board shows could be either, so it is judged.
    if (claim is None and not missing_after
            and not any(reaches_person(index.task[a], index, now) for a in open_after)):
        return None

    # `stale`: the blocker is already gone. `waiting`: a person waits on the
    # agent. A paused goal sets aside only the first kind.
    stale, waiting, weak, nothing_waits = [], [], [], []
    # Wording doubts: unjudged entries that come from not guessing at text, not
    # from a read that failed. A paused goal does not give way to these.
    doubts = []
    held, unjudged = res["held"], res["unjudged"]
    # Reasons the claim is not false that no person holds: ordering inside the
    # agents' own queue, a paused goal, a wait on a peer, CI or an outside party.
    backed = res["backed"]
    rowbacked = []   # the part of `backed` that explains the whole row, not one blocker
    if open_after or missing_after:
        res["claims"].append(f"block_task: after {', '.join(open_after + missing_after)}")
    for a in missing_after:
        unjudged.append(f"after edge to task {a}, which is on no board read")
    quoted_only = bool(claim) and claim[0] == "quoted statement"
    if quoted_only:
        doubts.append("the claim is only in quoted text; whether it is the agent's own "
                      "claim is not guessed")
        unjudged.append(doubts[-1])
    if claim and claim[0] == "statement" and quote_unpaired(claim[3]):
        # Judged anyway: a strong finding stands whether or not it is quoted.
        doubts.append("a quote mark in the claim sentence does not close in that "
                      "sentence; whether the claim is quoted is not guessed")
        unjudged.append(doubts[-1])
    claim_ts = claim[1] if claim else 0
    text, whole = "", ""
    if claim:
        kind, cts, source, whole = claim
        res["claims"].append(f"{kind} ({source}, {fmt_ts(cts)}): {' '.join(whole.split())[:240]}")
        # A declaration is all about its blocker; a note names it in the
        # sentence that makes the claim.
        text = whole if kind == "declared wait" else claim_sentences(whole)
    claim_asks_person = asks_person(text)

    def known(found):
        # This task's own branch or worktree ("t-<this id>-base") is this
        # task. Another task's branch is not that task: a branch under review
        # can block while the task it is named after is done.
        if found.startswith(task["id"] + "-"):
            return task["id"]
        return found

    def ids(rx, words=None):
        # The ids in `words`, by default the claim sentences.
        return list(dict.fromkeys(known(f) for f in rx.findall(text if words is None else words)))

    # Not filtered: an item in a shape this script does not expect fails the
    # row loudly (could-not-judge) rather than dropping out unseen.
    own = task.get("reviews") or []

    # An id named in another sentence of the claiming statement may be the
    # blocker or may be other work. Neither is guessed. The task's own items
    # and edges are judged anyway, so they are skipped. A task or item id
    # there makes the row could-not-judge, but does not cancel a weak finding
    # about a blocker the claim sentence names. A doc id there joins the
    # unread docs instead: a doc is never read, so it can only be one more
    # hold, and it decides the row only when nothing else does (step 5).
    outside, docs_unread = [], []
    if claim and claim[0] != "declared wait":
        mine = {task["id"], *after, *(r.get("id") for r in own if isinstance(r, dict))}
        for rx in (TASK_ID, REVIEW_ID, DOC_ID):
            for other in ids(rx, whole):
                if other not in mine and other not in ids(rx):
                    # A doc is not read, so it can only be an unread hold.
                    (docs_unread if rx is DOC_ID else outside).append(
                        f"the statement names {other} outside the claim sentence; "
                        "whether it is the blocker is not guessed")

    def threads_of(owner):
        if owner is task:
            return threads
        if owner["id"] not in index.threads:
            try:
                index.threads[owner["id"]] = sources.threads(index.board_of[owner["id"]], owner["id"])
            except SourceError as e:
                index.threads[owner["id"]] = e
        got = index.threads[owner["id"]]
        if isinstance(got, SourceError):
            raise got
        return got

    def hold_item(item, label, owner, named=False):
        """Count an open item as held, unless a person's question on it is unanswered."""
        q = pending_question(item)
        if q:
            try:
                replied = replied_on_thread(q, threads_of(owner))
            except SourceError as e:
                unjudged.append(str(e))
                check_item_parts(item, weak.append)
                return
            if replied is None:
                unjudged.append(f"item {item['id']}: the person's question is on thread "
                                f"{q.get('threadId')}, which is not among the threads read")
                check_item_parts(item, weak.append)
                return
            if replied:
                q = None
        if q:
            waiting.append(f"open item {item['id']}: a person asked for more {fmt_ts(q.get('ts'))} "
                          f"(\"{str(q.get('text') or '')[:60]}\") and the agent has not answered since")
        elif NOTHING_WAITS.search((item.get("review") or {}).get("detail") or ""):
            (stale if named else nothing_waits).append(
                f"open item {item['id']} says in its own text that nothing waits on it")
        else:
            held.append(label)
        check_item_parts(item, weak.append)

    # 1. Blocking tasks: `after` edges and task ids the claim names.
    for tid in dict.fromkeys(open_after + ids(TASK_ID)):
        if tid == task["id"] or tid in missing_after:
            continue
        dep = index.task.get(tid)
        if dep is None:
            unjudged.append(f"names task {tid}, which is on no board read")
        elif not is_open_task(dep):
            stale.append(f"named blocker task {tid} is "
                          f"{'archived' if dep.get('archivedAt') else 'done'}")
        elif is_person_task(dep):
            held.append(f"task {tid} is open and assigned to a person ({dep.get('assignee')})")
        else:
            dep_items = [r for r in dep.get("reviews") or [] if item_holds(r)]
            dep_wait = dep.get("externalWait")
            if dep_items:
                for r in dep_items:
                    hold_item(r, f"task {tid} is agent work waiting on open item {r['id']}", dep)
            elif reaches_person(dep, index, now):
                held.append(f"task {tid} is agent work behind a task a person holds")
            elif tid in open_after and not claim_asks_person:
                # The edge is the queue's order, and the claim asks no person.
                backed.append(f"after edge to open agent task {tid}")
            elif dep_wait and (dep_wait.get("until") or 0) > now:
                weak.append(f"blocker task {tid} is agent work, itself in a declared wait "
                            f"(\"{dep_wait.get('what', '')[:80]}\")")
            else:
                weak.append(f"blocker task {tid} is agent work ({dep.get('assignee')}, "
                            f"{dep.get('status')}) with no open item for a person")

    # 2. Review items the claim names, else the task's own open items.
    named_items = list(dict.fromkeys(ids(REVIEW_ID)))
    for rid in named_items:
        hit = index.review.get(rid)
        if hit is None:
            unjudged.append(f"names review item {rid}, which is on no board read")
            continue
        item = hit[0]
        if (item.get("review") or {}).get("withdrawnAt"):
            stale.append(f"named item {rid} was withdrawn {fmt_ts(item['review']['withdrawnAt'])}")
        elif item.get("answer"):
            ans = item["answer"]
            when = "before" if (ans.get("ts") or 0) <= claim_ts else "after"
            stale.append(f"named item {rid} was answered {fmt_ts(ans.get('ts'))} by "
                          f"{ans.get('by', '?')} (\"{str(ans.get('text', ''))[:60]}\"), {when} the claim")
        else:
            hold_item(item, f"open item {rid}: {(item.get('review') or {}).get('headline', '')[:80]}",
                      hit[1], named=True)
    own_open = [r for r in own if review_open(r)]
    if not named_items:
        for r in own_open:
            hold_item(r, f"task's own open item {r['id']}: "
                         f"{(r.get('review') or {}).get('headline', '')[:80]}", task)

    # 3. Pull requests the claim names (claim sentences only: a PR mentioned
    #    elsewhere in a note is usually finished work, not the blocker).
    for repo, n in pr_refs(text, repos):
        if repo is None:
            doubts.append(f"names PR #{n}, but the board maps to {len(repos)} repos, "
                          "so the repo is unknown")
            unjudged.append(doubts[-1])
            continue
        try:
            pr = sources.pr(repo, n)
        except SourceError as e:
            unjudged.append(str(e))
            continue
        state = pr.get("state")
        if state == "MERGED":
            stale.append(f"named PR {repo}#{n} was merged {pr.get('mergedAt')}")
        elif state == "CLOSED":
            stale.append(f"named PR {repo}#{n} was closed {pr.get('closedAt')}")
        elif pr.get("reviewDecision") == "APPROVED":
            stale.append(f"named PR {repo}#{n} is open and already approved")
        else:
            held.append(f"PR {repo}#{n} is open, review decision {pr.get('reviewDecision') or 'none'}")

    # 4. Threads: the task's own, and threads it links to.
    linked = []
    for ln in task.get("links") or []:
        if ln.get("kind") == "thread" and ln.get("docId") and ln.get("threadId"):
            try:
                linked.append(sources.thread(ws, ln["docId"], ln["threadId"]))
            except SourceError as e:
                unjudged.append(str(e))
    for th in linked:
        cs = th.get("comments") or []
        if thread_open(th) and cs and not is_person_author(cs[-1].get("author")):
            held.append(f"linked open thread {th.get('id')} ends on an agent's comment, "
                        "awaiting a person (a thread, not a review item)")
    pc = last_person_comment(list(threads or []) + linked)
    st = statements(task, list(threads or []) + linked)
    # Filing or revising a review item is the agent's reply too.
    last_agent = max([st[-1][0] if st else 0] + [t for r in own for t in item_times(r)])
    if pc and ts_of(pc) > max(last_agent, claim_ts):
        waiting.append(f"a person commented last on an open thread ({fmt_ts(pc.get('ts'))}: "
                      f"\"{str(pc.get('text') or '')[:80]}\") and no agent statement followed")

    # 5. Docs the claim names. A suggested edit an agent made waits on a
    #    person, but the server's suggestions route binds the doc, and a bind
    #    can write a stale copy over the file on disk. So no doc is read, and
    #    a named or linked doc is not judged.
    #    An unread doc can only add a hold, never a strong finding, so its
    #    note decides the row only when nothing else does.
    named_docs = ids(DOC_ID)
    docs_unread += [f"names a doc; pending suggestions not read ({doc})" for doc in named_docs]
    for doc in dict.fromkeys(ln.get("docId") for ln in task.get("links") or []
                             if ln.get("kind") == "doc" and ln.get("docId")):
        if doc not in named_docs:
            docs_unread.append(f"links a doc; pending suggestions not read ({doc})")

    # An item that says nothing waits on it holds nothing. Beside another
    # held blocker it is only a note; alone, it shows the claim is stale.
    (weak if held else stale).extend(nothing_waits)

    # 6. A paused goal holds every task under it.
    goal = task.get("goal")
    paused = False
    pause_unknown = None
    gstate = index.goals.get(ws, {}).get(goal)
    if gstate is not None and gstate.get("status") in PAUSED_GOAL_STATUSES:
        paused = True
    elif gstate is None and goal and ws in index.goal_errors:
        pause_unknown = (f"goal statuses unreadable, so whether the goal is paused is unknown: "
                         f"{index.goal_errors[ws]}")
    elif gstate is None and goal:
        # The board's goal list was read and does not hold this task's goal.
        pause_unknown = (f"goal {goal} is not in the board's goal list, so whether it is "
                         "paused is unknown")

    # 7. A declared wait that asks no person to act is on a peer, CI or an
    #    outside party, and is backed.
    if (claim and claim[0] == "declared wait" and not claim_asks_person):
        rowbacked.append(f"declared wait on a peer, CI, a threshold or an outside party "
                         f"({' '.join(whole.split())[:80]})")
        backed.extend(rowbacked)

    # 8. Nothing a person holds.
    if (not held and not backed and not stale and not waiting and not weak and not unjudged
            and not outside and not docs_unread):
        msg = "the claim names no open item, person-owned task, open PR or open thread"
        answered = [r for r in own if r.get("answer")]
        if answered:
            last = max(answered, key=lambda r: r["answer"].get("ts") or 0)
            msg += (f"; the task's last item {last['id']} was answered "
                    f"{fmt_ts(last['answer'].get('ts'))} (\"{str(last['answer'].get('text', ''))[:50]}\")")
        else:
            msg += ", and the task has no open item for a person"
        weak.append(msg)

    # A pause that cannot be read could clear a finding that would flag, so it
    # makes such a row could-not-judge. It changes nothing on a held row.
    if pause_unknown and (stale or weak) and not held:
        unjudged.append(pause_unknown)

    # A strong finding stands alone. A weak one means "nothing a person
    # holds", which a source that could not be read may contradict. Backing
    # that explains one blocker (an ordering edge) does not hide a weak
    # finding about another; backing of the whole row does.
    # The pause is applied only when every source was read: an unread one
    # could hold a finding the pause would hide. A wording doubt is not a
    # failed read, so it stays a note on the cleared row.
    failed = [u for u in unjudged if u not in doubts]
    paused_applies = paused and not failed
    if paused_applies:
        # The pause is why the work does not move, whatever blocker the claim
        # names. It does not answer a person who is waiting on the agent.
        backed.append(f"goal {goal} is paused")
        res["set_aside"] = list(stale)
        backed.extend(f"finding set aside while the goal is paused: {e}" for e in stale)
        notes = [f"not guessed (the pause still applies): {d}" for d in doubts + outside]
        backed.extend(notes)
        unjudged[:] = []
        outside = []
        strong = waiting
        weak_for_verdict = []
    elif paused:
        # A failed read could hide a finding the pause does not cover: say so.
        # Only a person waiting on the agent flags.
        unjudged.extend(f"goal {goal} is paused, but a source could not be read, so this finding "
                        f"is neither set aside nor flagged: {e}" for e in stale)
        strong = waiting
        weak_for_verdict = []
    else:
        strong = stale + waiting
        weak_for_verdict = weak
    weak_counts = bool(weak_for_verdict) and not held and not rowbacked and not unjudged and not docs_unread
    if strong or weak_counts:
        res["verdict"] = FLAGGED
        res["evidence"] = strong + (weak_for_verdict if weak_counts else [])
    elif paused_applies:
        res["verdict"] = CLEARED
    elif unjudged or outside or (docs_unread and not held and not backed):
        res["verdict"] = UNJUDGED
    else:
        res["verdict"] = CLEARED
    res["weak_beside_held"] = weak if held else []
    unjudged.extend(outside)
    unjudged.extend(docs_unread)
    return res


def check_item_parts(item, flag):
    rv = item.get("review") or {}
    if SAYS_NONBLOCKING.search(rv.get("detail") or ""):
        flag(f"open item {item['id']} says in its own text that it will not block")
    for opt in rv.get("options") or []:
        words = f"{opt.get('label', '')} {opt.get('detail', '')}"
        if AGENT_PART.search(words) and PERSON_PART.search(words):
            flag(f"open item {item['id']} offers option \"{opt.get('label', '')[:50]}\", "
                 "which splits off a part the agent can do first (wording match)")
            break


# --- run ---------------------------------------------------------------------------

def run(boards, sources, now, repos_by_board):
    rows, board_errors = {}, {}
    for ws in boards:
        try:
            rows[ws] = sources.tasks(ws)
        except SourceError as e:
            board_errors[ws] = str(e)
    index = Index(rows)
    for ws in rows:
        try:
            index.goals[ws] = sources.goals(ws)
        except SourceError as e:
            index.goal_errors[ws] = str(e)
    results = []
    for ws, tasks in rows.items():
        for t in tasks:
            if not isinstance(t, dict) or not is_open_task(t):
                continue
            threads, terr = None, None
            if t.get("status") in CLAIM_STATUSES:
                try:
                    threads = sources.threads(ws, t["id"])
                except SourceError as e:
                    terr = str(e)
            try:
                r = judge(t, ws, index, sources, repos_by_board.get(ws, []), now, threads, terr)
            except Exception as e:  # a row in a shape this script does not expect
                r = {"board": ws, "task": t.get("id", "?"), "title": t.get("title", ""),
                     "status": t.get("status"), "assignee": t.get("assignee", ""),
                     "claims": [], "evidence": [], "held": [], "backed": [], "weak_beside_held": [], "set_aside": [],
                     "verdict": UNJUDGED,
                     "unjudged": [f"judging this row failed: {type(e).__name__}: {e}"]}
            if r:
                results.append(r)
    return results, board_errors


def report(results, board_errors, n_boards, verbose):
    by = {FLAGGED: [], CLEARED: [], UNJUDGED: []}
    for r in results:
        by[r["verdict"]].append(r)
    lines = [
        f"Blocked-claim check: {n_boards - len(board_errors)} of {n_boards} boards read. "
        f"{len(results)} open tasks claim a block: {len(by[FLAGGED])} flagged, "
        f"{len(by[CLEARED])} cleared, {len(by[UNJUDGED])} could not be judged."]
    for ws, err in board_errors.items():
        lines.append(f"!! BOARD COULD NOT BE READ: {ws}: {err}. Its tasks were not judged.")
    if by[UNJUDGED]:
        lines.append("")
        lines.append(f"!! COULD NOT JUDGE ({len(by[UNJUDGED])}). These are NOT cleared:")
        for r in by[UNJUDGED]:
            lines.append(f"- {r['board']} {r['task']} [{r['status']}] {r['title'][:90]}")
            for u in r["unjudged"]:
                lines.append(f"    could not judge: {u}")
    if by[FLAGGED]:
        lines.append("")
        lines.append(f"FLAGGED ({len(by[FLAGGED])}):")
        for r in by[FLAGGED]:
            lines.append(f"- {r['board']} {r['task']} [{r['status']}, {r['assignee']}] {r['title'][:90]}")
            for c in r["claims"]:
                lines.append(f"    claim: {c}")
            for e in r["evidence"]:
                lines.append(f"    evidence: {e}")
            for h in r["held"]:
                lines.append(f"    held by a person: {h}")
            for w in r.get("weak_beside_held", []):
                lines.append(f"    note: {w}")
            for e in r.get("set_aside", []):
                lines.append(f"    set aside by the paused goal: {e}")
            for u in r["unjudged"]:
                lines.append(f"    also could not judge: {u}")
    aside = [r for r in by[CLEARED] if r.get("set_aside")]
    if aside:
        lines.append("")
        lines.append(f"SET ASIDE BY A PAUSED GOAL ({len(aside)}). Cleared, but each finding below says "
                     "its blocker is already gone:")
        for r in aside:
            lines.append(f"- {r['board']} {r['task']} [{r['status']}] {r['title'][:90]}")
            for e in r["set_aside"]:
                lines.append(f"    set aside: {e}")
    if verbose and by[CLEARED]:
        lines.append("")
        lines.append(f"CLEARED ({len(by[CLEARED])}):")
        for r in by[CLEARED]:
            lines.append(f"- {r['board']} {r['task']} [{r['status']}] {r['title'][:90]}")
            for h in r["held"]:
                lines.append(f"    held by a person: {h}")
            for b in r.get("backed", []):
                lines.append(f"    backed: {b}")
            for w in r.get("weak_beside_held", []):
                lines.append(f"    note: {w}")
            for u in r["unjudged"]:
                lines.append(f"    not read: {u}")
    return "\n".join(lines)


def exit_code(results, board_errors):
    if any(r["verdict"] == FLAGGED for r in results):
        return 1
    if board_errors or any(r["verdict"] == UNJUDGED for r in results):
        return 3
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--server", help="board server URL (default: board_server_url in the local: block)")
    ap.add_argument("--board", action="append", help="workspace id; repeatable (default: every board in registry.yaml)")
    ap.add_argument("--registry", help="registry.yaml path (default: the one beside scripts/)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="also list cleared tasks")
    args = ap.parse_args(argv)
    try:
        server = args.server or local_config.get("board_server_url")
    except local_config.LocalConfigError as e:
        print(f"COULD NOT RUN: {e}. Set board_server_url in the local: block or pass --server.")
        return 2
    reg_path = args.registry or os.path.join(os.path.dirname(HERE), "registry.yaml")
    try:
        with open(reg_path, encoding="utf-8") as f:
            repos_by_board = parse_registry(f.read())
    except OSError as e:
        print(f"COULD NOT RUN: cannot read registry: {e}")
        return 2
    boards = list(dict.fromkeys(args.board or sorted(repos_by_board)))
    if not boards:
        print("COULD NOT RUN: no workspace_id in registry.yaml")
        return 2
    try:
        results, board_errors = run(boards, Sources(server), time.time() * 1000, repos_by_board)
    except Exception as e:  # never a traceback: an unexpected failure is "could not run"
        print(f"COULD NOT RUN: unexpected {type(e).__name__}: {e}")
        return 2
    if len(board_errors) == len(boards):
        print(f"COULD NOT RUN: no board could be read. First error: {next(iter(board_errors.values()))}")
        return 2
    if args.json:
        print(json.dumps({"results": results, "board_errors": board_errors}, indent=1))
    else:
        print(report(results, board_errors, len(boards), args.verbose))
    return exit_code(results, board_errors)


if __name__ == "__main__":
    sys.exit(main())
