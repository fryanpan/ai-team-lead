#!/usr/bin/env python3
"""Rolling-window burn watch with a per-project floor. Zero LLM turns.

The gap this fills: fleet_burn_report.py answers "who burned the most TODAY",
and the token-watch cron reads the WEEKLY meter 3x/day. Neither can see the
failure that actually cost us two accounts on 2026-08-31 — one project fanning
out subagents hard enough to exhaust a **5-hour session window** in about two
hours, entirely between two checks of a daily instrument.

So this measures the thing that breaks: burn inside a trailing window, split by
project, against a priority order.

The policy is a FLOOR, not a CAP (Bryan, 2026-08-31): "I want workspaces to keep
moving as fast as we have tokens for. But I don't want to sacrifice higher
priority projects like QB." A low-priority project is free to consume the whole
window while the protected projects are idle. It gets throttled only when its
burn is on track to eat the reserve the protected ones would need.

Flags:
  --window-hours N    trailing window (default 5, the session-limit window)
  --json              machine-readable output
  --notify            send a push when the verdict is BREACH
  --wake              hive-message Team Lead when the verdict TURNS to BREACH
  --decide TEXT       record a standing decision for this breach and stop re-asking
  --state PATH        verdict state file (default under Application Support)

A recorded decision is what separates a monitor from a nag. Without one, every
re-wake re-litigates the same call with no memory of the last one -- which is
the "surfaced it again" failure wearing a different hat. `--decide` stores the
call and the share it was made at; the watch then stays quiet until the picture
materially worsens (WORSEN_PP) or the decision goes stale (DECISION_TTL_MIN),
and every later wake carries the standing decision so it is amended rather than
made from scratch.

What it does NOT do: throttle anyone. Pausing or slowing a peer's workflow is
Tier 2 in docs/process/token-control.md — a judgement call, not a threshold. The
script's whole job is to make sure that call gets made inside 15 minutes instead
of at the next daily read, which is the failure that cost two accounts in one
evening on 2026-08-31. Detection on a timer, action by a person or by Team Lead.
"""
import json, os, re, subprocess, sys, glob, datetime, time

def argval(flag, default, cast=str):
    """A flag with no value after it is a typo, not a crash.

    `--resets` as the last word on the line raised IndexError from inside an
    import-time constant, so the script died before printing anything -- the
    one thing a watcher must never do. Say which flag is missing its value.
    """
    if flag not in sys.argv:
        return default
    i = sys.argv.index(flag) + 1
    if i >= len(sys.argv):
        sys.exit("%s needs a value after it" % flag)
    return cast(sys.argv[i])

HOME = os.path.expanduser("~")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_config  # noqa: E402

# The folder that holds this checkout, as a physical path. The other project
# checkouts sit beside it, and project_of() matches transcript folders to them.
CHECKOUTS_DIR, CHECKOUTS_DIR_ERROR = local_config.try_read(
    local_config.checkouts_dir)


def encoded(path):
    """A folder's path the way a transcript folder spells it: every character
    that is not a letter or a digit becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def checkout_prefixes():
    """What a transcript folder's name holds just before the project's own
    folder name: the checkouts folder, spelled as a transcript folder spells
    it. A link to that folder from the home folder under the same name is a
    second spelling, and a session started through it is filed under that."""
    if not CHECKOUTS_DIR:
        return []
    spellings = [CHECKOUTS_DIR]
    linked = os.path.join(HOME, os.path.basename(CHECKOUTS_DIR))
    if linked != CHECKOUTS_DIR and os.path.realpath(linked) == CHECKOUTS_DIR:
        spellings.append(linked)
    return [encoded(s) + "-" for s in spellings]


CHECKOUT_PREFIXES = checkout_prefixes()
_PROJECTS_NOT_MAPPED_SAID = False
PROJ = os.path.join(HOME, ".claude", "projects")
WINDOW_H = argval("--window-hours", 5.0, float)
AS_JSON = "--json" in sys.argv
NOTIFY = "--notify" in sys.argv
WAKE = "--wake" in sys.argv
# Acting on the finding, not just reporting it. Off by default so a
# by-hand run stays a read; the monitor loop passes it.
ENFORCE = "--enforce" in sys.argv
RECENT_H = argval("--recent-hours", 1.0, float)
# A peer that has already given everything it can give. Re-asking it is the
# failure this whole day was spent removing: an alert firing at a target that
# cannot act on it. ClientOrg on 2026-09-03 was 66% of recent burn and ALL of it
# was Bryan's own live review -- no fan-out left to cut, and a throttle there
# would have been a throttle on Bryan.
ACK_HOLD = argval("--ack-hold", "", str)
ACK_REASON = argval("--ack-reason", "", str)
ACK_QUIET_MIN = 240


def _hive_url():
    """(base URL of the hive broker, "") from this machine's local values
    (the `local:` block of registry.yaml, read by local_config.py), or
    (None, why) when they cannot be read. There is no built-in address."""
    return local_config.try_read(
        lambda: local_config.get("hive_url").rstrip("/"))


HIVE_URL, HIVE_URL_ERROR = _hive_url()
HIVE = f"{HIVE_URL}/send-message" if HIVE_URL else None
HIVE_PEERS = f"{HIVE_URL}/list-peers" if HIVE_URL else None


def hive_unreadable(what):
    """Say on stderr, every time, that a hive call was skipped and why."""
    print(f"!! budget-watch: {what} NOT DONE. {HIVE_URL_ERROR}", file=sys.stderr)


TEAM_LEAD_STABLE_ID = "6e87a52503d5"
# While a breach persists, re-wake on this cadence. A breach that is still true
# an hour later is still costing quota, and one notification that scrolled past
# is indistinguishable from none — the same "surfaced once" failure the whole
# script exists to fix.
REWAKE_MINUTES = 60
DECIDE = argval("--decide", "", str)
# The script CANNOT read a /usage meter -- they live behind a slash command in a
# session pane, and driving a pane to scrape one is forbidden (see CLAUDE.md).
# So meter readings are entered by hand and carried in the state file, where the
# thing that makes them trustworthy is that their AGE is printed next to them.
RECORD_METER = argval("--record-meter", "", str)
METER_ALL = argval("--all-models", None, float)
METER_FABLE = argval("--fable", None, float)
METER_RESETS = argval("--resets", "", str)
# The SESSION (5h) reset instant, as the /usage panel prints it -- "resetting
# 3:29pm". This is the only place the 5-hour window's PHASE exists. It cannot be
# derived from the transcripts: a window opens at the first turn after the
# previous one closes, so the phase is only recoverable from an idle gap, and a
# fleet that is busy enough for this watch to matter never has one. Reconstructing
# the boundaries from disk over five different lookbacks returned two different
# phases hours apart, each internally consistent -- the derivation reads back
# whatever phase its scan happened to start on.
SESSION_RESETS = argval("--session-resets", "", str)
# The session meter's own percentage at that read, e.g. 53. The ONLY
# authoritative instrument -- it is what actually stops work. Recorded so the
# watcher can check its token proxy against it instead of leaving a human to
# adjudicate the two by hand, which is what has happened.
SESSION_PCT = argval("--session-pct", None, float)
# --from-statusline fills the reading from the file scripts/usage_statusline.py
# writes on every status-bar render: the live meter, no pane driven, no hand entry.
# It carries no Fable bar, so --fable still comes from /usage. A reading older than
# STATUSLINE_MAX_AGE_S is refused rather than recorded as if it were live.
STATUSLINE_FILE = os.path.expanduser(
    "~/Library/Application Support/team-lead/usage-latest.json")
STATUSLINE_MAX_AGE_S = 1800
if "--from-statusline" in sys.argv:
    try:
        with open(STATUSLINE_FILE) as _f:
            _sl = json.load(_f)
    except (OSError, ValueError) as _e:
        sys.exit(f"--from-statusline: could not read {STATUSLINE_FILE}: {_e}")
    _age = time.time() - _sl.get("captured_at", 0)
    if _age > STATUSLINE_MAX_AGE_S:
        sys.exit(f"--from-statusline: reading is {_age / 60:.0f} min old, "
                 f"refusing to record it as live")
    def _iso(epoch):
        return datetime.datetime.fromtimestamp(epoch).astimezone().isoformat(
            timespec="seconds")
    RECORD_METER = RECORD_METER or _sl.get("account") or ""
    _wk, _5h = _sl.get("seven_day") or {}, _sl.get("five_hour") or {}
    if METER_ALL is None and _wk.get("used_percentage") is not None:
        METER_ALL = float(_wk["used_percentage"])
        METER_RESETS = METER_RESETS or _iso(_wk["resets_at"])
    if SESSION_PCT is None and _5h.get("used_percentage") is not None:
        SESSION_PCT = float(_5h["used_percentage"])
        SESSION_RESETS = SESSION_RESETS or _iso(_5h["resets_at"])
# A standing decision holds until the situation moves against it by this many
# percentage points of unprotected share, or until it simply ages out. Both are
# needed: "let it run" can be right at 72% and wrong at 85%, and it can also be
# right at 18:30 and stale by morning.
WORSEN_PP = 0.06
DECISION_TTL_MIN = 240
# How long the breach must stay GONE before a standing decision is discarded.
# Anything shorter treats a single quiet sample as the end of the episode.
EPISODE_OVER_MIN = 90
STATE = argval("--state", os.path.join(
    HOME, "Library", "Application Support", "team-lead", "budget-watch.json"))

# ---------------------------------------------------------------- policy
# Protected projects get a reserved share of the window. The reserve is what we
# refuse to let a lower-priority project spend, NOT an allocation they must use.
# Keyed on the project directory name, which is what the transcript path encodes.
#
# Keep this list SHORT and tied to committed weekly goals. A project that is not
# named here is unprotected, which is the correct default: most weeks most
# projects are not load-bearing, and protecting everything protects nothing.
# The names live OUTSIDE this repo, which is public: a protected project is by
# definition one Bryan is working on this week, and that is exactly what should
# not be inferable from a public commit. Same split as the scrub denylist.
#
# Format is a JSON object of {project-directory-name: reserved-share}. A missing
# or unreadable file falls back to the coordination entry alone, which is the
# safe direction — under-protecting throttles work, over-protecting silently
# lets a project dodge the budget.
PROTECTED_PATH = argval("--protected", os.path.join(
    HOME, ".config", "team-lead", "protected-projects.json"))


def _load_protected():
    fallback = {"ai-team-lead": 0.10}
    try:
        with open(PROTECTED_PATH) as fh:
            loaded = json.load(fh)
    except FileNotFoundError:
        return fallback, "no file at %s" % PROTECTED_PATH
    except (OSError, ValueError) as exc:
        return fallback, "%s unreadable: %s" % (PROTECTED_PATH, exc)
    if not isinstance(loaded, dict) or not loaded:
        return fallback, "%s is not a non-empty object" % PROTECTED_PATH
    bad = {k: v for k, v in loaded.items()
           if not isinstance(v, (int, float)) or not 0 < v <= 1}
    if bad:
        return fallback, "%s has shares outside (0, 1]: %s" % (
            PROTECTED_PATH, ", ".join(sorted(bad)))
    return dict(loaded), None


PROTECTED, PROTECTED_WARNING = _load_protected()
# Below this share of the window, nobody is throttled regardless of the split —
# a quiet fleet has no contention to resolve.
FLOOR_ENGAGE = 0.55

# ---------------------------------------------------- the absolute ceiling
# Everything above this point measures the SPLIT between projects. A split is
# scale-free: the identical "unprotected holds 64%" line prints at 4% of the
# pool and at 96%. So the share verdict was green through every session-limit
# hit it was built to catch, and was not wrong -- it was answering a different
# question than the one that matters when the window empties.
#
# These thresholds are MEASURED, not chosen. Claude Code records every 5-hour
# rate-limit rejection in the transcript as
# `quotaLimits{"rateLimitType":"five_hour","status":"rejected"}`, so the exact
# moment each episode began is on disk. Reconstructing the rolling 5h burn at
# the first rejection of each episode (2026-08-29 to 2026-09-01):
#
#   08-29 12:38   507M      09-01 01:33   442M   <- lowest
#   08-31 15:27   472M      09-01 13:31   658M
#   08-31 17:04   695M      09-03 14:20   864M   <- highest
#   08-31 22:18   503M      09-03 14:56   814M
#
# Eight episodes, lowest 442M, median 505M. The two on 09-03 were reconstructed
# the same way after the fact and did NOT move the floor -- they widened the
# top of the range, which is the direction that argues for acting earlier, not
# for raising the ceiling. So the window can empty anywhere from
# ~440M up. CEILING sits below the lowest observed failure, not near the median:
# a threshold set at the median is green through half of the events it exists
# to predict. WATCH at 300M is the last point where reducing fan-out still
# changes the outcome.
#
# Three honest limits, all of which argue for acting EARLY rather than trusting
# the number precisely:
#   - It sums raw tokens, and cache reads bill far cheaper than fresh input, so
#     this correlates with exhaustion rather than measuring it. That is why the
#     spread is 442M-695M rather than a clean line.
#   - It is fleet-wide, while the limit is per-account. Same thing while the
#     fleet runs on one account; not once sessions are split across accounts.
#   - It is a leading indicator only. The EXACT signal is the rejection record
#     itself -- see check_rate_limit_hits in fleet_healthcheck.py, which reads
#     the same transcripts and needs no calibration at all.
#
# Re-derive after any new episode instead of trusting these forever.
WINDOW_WATCH_TOKENS = argval("--watch-tokens", 300_000_000, int)
WINDOW_CEILING_TOKENS = argval("--ceiling-tokens", 420_000_000, int)

def worsened_since(decision, unprotected_share, fleet_tokens):
    """Has the picture actually moved against a standing decision?

    The split alone cannot answer this. Unprotected share rises whenever a
    PROTECTED peer goes quiet, so a fleet whose total burn is FALLING can
    manufacture a rising share and wake a human to re-decide a breach that is
    receding. On 2026-09-02 23:00 that is exactly what happened: fleet total
    459M -> 454M, unprotected share 73% -> 82%, because project-alpha
    (protected) dropped 25% -> 16%. Nothing got worse; the alert said it had,
    and the wake cost a turn at 11pm.

    Same lesson as d7c2073 -- let the level decide severity, not the split --
    reaching the wake path, which that commit did not touch. A wake now needs
    BOTH: the split moved against the decision by WORSEN_PP, AND the fleet is
    burning more than when the decision was recorded.

    No margin on the level test on purpose. A second uncalibrated number is
    what this file already has too many of; the WORSEN_PP move is the
    magnitude test and the level is only a direction check.

    The split test saturates, though: once unprotected share is 99% it cannot
    move another WORSEN_PP, and a fleet that then doubles its burn would wake
    nobody. So a material rise in the LEVEL is sufficient on its own. The step
    reuses WORSEN_PP against the ceiling rather than introducing a third
    uncalibrated constant -- this file already has more of those than it can
    revalidate.

    A decision recorded before this field existed carries no `tokens`, so it
    falls back to the share-only test rather than going permanently silent.
    """
    at = decision.get("tokens")
    if at and fleet_tokens - at >= WORSEN_PP * WINDOW_CEILING_TOKENS:
        return True                      # burn itself ran away; split is moot
    if unprotected_share - decision.get("share", 0) < WORSEN_PP:
        return False
    if not at:
        return True
    return fleet_tokens > at


def wake_now(worsened, aged_out, mins_since_last_wake):
    """Gate a justified wake behind a floor on how often it can fire.

    A signal can be correct and still useless. On 2026-09-03 11:30 burn rose
    341M -> 381M -- a real 40M worsening that the level test rightly caught --
    twelve minutes after an escalation had gone to Bryan and was awaiting his
    answer. There was no second decision to make in those twelve minutes, and
    the decision branch had no REWAKE_MINUTES floor at all, so a fleet climbing
    steadily can wake on every run.

    The floor applies to ageing out as well. DECISION_TTL_MIN already clears it
    by a wide margin, but a floor that holds only because another constant
    happens to be larger is not a floor.

    This trades latency for signal: something that gets dramatically worse
    inside the window waits up to REWAKE_MINUTES to be reported. That is the
    right trade for a human who cannot act twice in an hour anyway, and the
    standing decision already names when the next reading is taken.
    """
    if not (worsened or aged_out):
        return False
    if mins_since_last_wake is None:
        return True
    return mins_since_last_wake >= REWAKE_MINUTES


def aged_into_a_question(decision, age_min, fleet_tokens, now_iso):
    """Has a standing decision aged out into something worth waking for?

    The TTL exists so a decision cannot govern an episode forever. It is not a
    reason to re-ask about an episode that is RECEDING. At 03:57 on 2026-09-03
    it woke a human for a fleet burning 304M against a decision recorded at
    410M -- the fourth consecutive wake reporting an escalation while burn fell
    151M, and the same shape as the split-vs-level bug in worsened_since: an
    alert firing on something that got better.

    Below the level the call was made at, the call is still comfortably right.
    Restart its clock instead, ratcheting the stored level down to the current
    one so a genuine rebound still fires through worsened_since.

    This cannot make a decision immortal. Once the breach itself clears, the
    verdict stops being BREACH and carry_decision discards the decision after
    EPISODE_OVER_MIN. Re-stamping only defers the question while the answer is
    visibly still yes.

    Mutates `decision` in place when it defers, so the caller writes the
    refreshed clock back to the state file.
    """
    if not (age_min is None or age_min >= DECISION_TTL_MIN):
        return False
    at = decision.get("tokens")
    if at and fleet_tokens < at:
        decision["at"] = now_iso
        decision["tokens"] = fleet_tokens
        return False
    return True


def carry_decision(decision, verdict, now):
    """Should a standing decision survive this wake?

    A decision governs an EPISODE, not a sample. The original rule dropped it
    the instant one wake came back non-breach, which sounds like "the breach it
    was made about is over" and is not: the fleet oscillates across the
    threshold, so a single quiet sample between two breaches erased the decision
    and the next breach asked from scratch. That is exactly the hourly
    re-litigation --decide exists to stop, reintroduced by the code meant to
    scope it.

    An episode ends only once the breach has stayed gone for EPISODE_OVER_MIN.
    Staleness is handled separately by DECISION_TTL_MIN and WORSEN_PP.
    """
    if not decision:
        return None
    if verdict == "BREACH":
        decision.pop("clear_since", None)      # still the same episode
        return decision
    since = decision.get("clear_since")
    if not since:
        decision["clear_since"] = now.astimezone().isoformat(timespec="seconds")
        return decision
    if _mins_since_iso(since, now) >= EPISODE_OVER_MIN:
        return None                            # episode genuinely over
    return decision


def _mins_since_iso(iso, now):
    """Minutes between an ISO timestamp and now; a huge number if unparseable,
    so a corrupt value expires a decision rather than pinning it forever."""
    try:
        from datetime import datetime as _dt
        return (now.astimezone() - _dt.fromisoformat(iso)).total_seconds() / 60
    except Exception:
        return float("inf")


def encode(c): return re.sub(r"[/_.]", "-", c)
def sh(a): return subprocess.run(a, capture_output=True, text=True).stdout

def project_of(transcript_dir):
    """Map an encoded project dir back to a coarse project key.

    Worktrees live under the parent repo, so a session in
    .../project-alpha/worktrees/feature-worktree/... must bill to
    project-alpha — otherwise a project dodges its own budget simply by
    working in a worktree, which is where the heaviest work usually happens.
    """
    global _PROJECTS_NOT_MAPPED_SAID
    name = os.path.basename(transcript_dir)
    if not CHECKOUTS_DIR:
        if not _PROJECTS_NOT_MAPPED_SAID:
            _PROJECTS_NOT_MAPPED_SAID = True
            print("budget-watch: transcript folders NOT MAPPED to projects, "
                  "each is billed under its own folder name: "
                  f"{CHECKOUTS_DIR_ERROR}", file=sys.stderr)
        return name
    # the encoded dir is the full path with separators flattened; the project
    # is what follows the checkouts folder, wherever in the name that sits
    at = [(name.find(p), p) for p in CHECKOUT_PREFIXES if p in name]
    if not at:
        return name
    start, prefix = min(at)
    rest = [p for p in name[start + len(prefix):].split("-") if p]
    if not rest:
        return name
    # rejoin greedily against known repo dirs
    for take in range(len(rest), 0, -1):
        cand = "-".join(rest[:take])
        if os.path.isdir(os.path.join(CHECKOUTS_DIR, cand)):
            return cand
    return rest[0]

def transcripts_under(project_dir):
    """Every transcript billing to this project, subagents included.

    The plain `<dir>/*.jsonl` glob this replaced saw ONLY main-agent sessions.
    Subagent transcripts live one and two levels down --
    `<dir>/<session-id>/subagents/agent-*.jsonl` -- and there are thousands of
    them. Measured 2026-09-01: the old glob reported 185M for the trailing 5h
    while the true figure was 455M, a 2.4x undercount.

    That is this instrument's whole reason for existing, inverted. It was built
    after 2026-08-31, where the finding was that subagent fan-out was 77% of
    fleet burn and "invisible to the report we actually read" -- and it shipped
    with the same blindness, so it reported OK through the burn it was added to
    catch. A watcher that cannot see the dominant consumer is not a quieter
    watcher, it is a green light.
    """
    return glob.glob(os.path.join(project_dir, "**", "*.jsonl"), recursive=True)


def main_transcripts(project_dir):
    """Top-level session transcripts only -- no subagents.

    The sibling above deliberately sweeps subagents in, because they SPEND.
    This one deliberately leaves them out, because context size is only
    actionable where somebody can act on it: a subagent's context dies with
    the subagent and there is nothing for anyone to clear.
    """
    return glob.glob(os.path.join(project_dir, "*.jsonl"))


# Transcripts grow to gigabytes, and this runs every few minutes. Reading each
# one whole took over a minute and filled the machine's file cache, pushing
# everybody's apps out to swap. Records are appended in time order, so only the
# tail can hold a recent turn.
TAIL_START_BYTES = 8 * 1024 * 1024
# A record can land a little after a later-stamped one; look this much further.
TAIL_SLACK = datetime.timedelta(hours=1)


def line_time(line):
    """The record's own timestamp, or None."""
    try:
        o = json.loads(line)
        dt = datetime.datetime.fromisoformat(
            (o.get("timestamp") or "").replace("Z", "+00:00"))
        return dt if dt.tzinfo else None
    except Exception:
        return None


def open_at_tail(path, cutoff, start=None):
    """Open a transcript at a line from before `cutoff`, as late in the file as
    doubling finds one. Reads from the top when there is no such line."""
    f = open(path, "rb")
    size = os.fstat(f.fileno()).st_size
    n = start or TAIL_START_BYTES
    while n < size:
        f.seek(size - n)
        f.readline()                     # a part line
        pos = f.tell()
        for _ in range(200):             # past records with no timestamp
            line = f.readline()
            if not line:
                break
            dt = line_time(line)
            if dt is not None:
                if dt < cutoff - TAIL_SLACK:
                    f.seek(pos)
                    return f
                break
        n *= 2
    f.seek(0)
    return f


def session_context(path, recent_cutoff):
    """(context_tokens, recent_turns) for one session.

    Context is read off the LAST billed turn rather than summed. A single
    assistant message's input + cache_read + cache_creation IS the context
    that turn paid for; summing would measure burn, which the trailing window
    already covers. Output is excluded -- it is the answer, not the context
    carried into the next turn.
    """
    ctx = 0
    turns = 0
    seen = set()
    try:
        f = open_at_tail(path, recent_cutoff)
    except OSError:
        return 0, 0
    with f:
        for line in f:
            try: o = json.loads(line)
            except Exception: continue
            msg = o.get("message") or {}
            u = msg.get("usage")
            if not u:
                continue
            rid = o.get("requestId") or msg.get("id")
            if rid is not None:
                if rid in seen:
                    continue
                seen.add(rid)
            ctx = (u.get("input_tokens", 0)
                   + u.get("cache_creation_input_tokens", 0)
                   + u.get("cache_read_input_tokens", 0))
            try:
                dt = datetime.datetime.fromisoformat(
                    (o.get("timestamp") or "").replace("Z", "+00:00"))
            except Exception:
                continue
            if dt >= recent_cutoff:
                turns += 1
    return ctx, turns


# Claude Code meters each model family separately, so a fleet can exhaust one
# sub-meter with the others barely touched. On 2026-09-03 the primary pool
# reached 100% on Fable while its all-models bar read 58%, and nothing here saw
# it: every figure this script produced summed the models together. Anything not
# in the map prints verbatim rather than being folded into "other" -- a model we
# do not recognise is exactly the one worth seeing by name.
# model-history: begin (old ids stay so old transcripts get a label)
MODEL_LABELS = {
    "claude-opus-4-8": "Opus 4.8",
    "claude-opus-5": "Opus 5",
    "claude-sonnet-5": "Sonnet",
    "claude-haiku-4-5-20251001": "Haiku",
    "claude-fable-5": "Fable",
    "claude-fable-5-1": "Fable 5.1",
    "claude-fable-5-2": "Fable 5.2",
    "claude-opus-5-5": "Opus 5.5",
    "claude-sonnet-5-5": "Sonnet 5.5",
    "claude-haiku-5-5": "Haiku 5.5",
}
# model-history: end

def model_label(model_id):
    return MODEL_LABELS.get(model_id, model_id) if model_id else "unknown"


def active_account():
    """The account this machine is currently billing to, or None.

    Read from the real binary, never the shell function, and never from the
    auth-method line -- "Claude Max account" is true of two different pools.
    """
    try:
        r = subprocess.run([os.path.join(HOME, ".local", "bin", "claude"),
                            "auth", "status", "--json"],
                           capture_output=True, text=True, timeout=20)
        return (json.loads(r.stdout) or {}).get("email") or None
    except Exception:
        return None


def account_changed(prev, cur):
    """True only when two KNOWN and different accounts bracket a run.

    A switch breaks the series: burn before and after belongs to different
    pools and must not be compared or extrapolated across. Missing data is not
    a switch -- `auth status` failing would otherwise announce a pool change on
    every flaky run, which is worse than saying nothing.
    """
    return bool(prev and cur and prev != cur)


def meter_age_hours(entry, now):
    """How old a hand-entered /usage reading is, in hours, or None.

    The script cannot read a meter: they live behind `/usage` in a session pane
    and driving one to scrape it is forbidden. So a reading is entered by hand
    and its VALUE is worth exactly what its AGE says it is. An unlabelled stale
    number is what produced "roughly 24%" for a pool that was actually at 58%.
    """
    try:
        t = datetime.datetime.fromisoformat(entry["read_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if t.tzinfo is None:
        t = t.astimezone()
    return (now - t).total_seconds() / 3600.0


# --- Estate view -------------------------------------------------------------
# A single-pool report cannot answer "how am I trending" on a machine that
# rotates between three weekly pools. The user, 2026-09-09: the watch "still
# doesn't take multiple account tokens into account."
#
# Two facts make the other pools readable without a live /usage on each:
#   1. An IDLE pool's meter can only RISE until its reset -- never fall. So a
#      stale reading on an idle pool is a FLOOR, and "remaining" derived from
#      it is a CEILING. That is a usable bound, unlike an unlabelled number.
#   2. A reading taken while the pool was still ACTIVE kept climbing after it.
#      Such a figure is an under-read, and saying so is the difference between
#      "personal is at 80%" and "personal is at 80% or worse, probably spent."
TOKENS_PER_POINT = argval("--tokens-per-point", 26_000_000, int)


def _parse_dt(v):
    try:
        t = datetime.datetime.fromisoformat(v)
    except (TypeError, ValueError):
        return None
    return t.astimezone() if t.tzinfo else t.astimezone()


def estate_rows(ledger, active, now):
    """One row per pool: used, remaining, reset, and how much to trust it."""
    rows = []
    for k in pools_by_next_reset(ledger):
        e = ledger[k]
        reset = _parse_dt(e.get("resets"))
        read_at = _parse_dt(e.get("read_at"))
        used = e.get("all_models")
        age = meter_age_hours(e, now)
        is_active = (k == active)
        if reset and now >= reset:
            quality, used_eff = "RESET since read - unknown, assume ~fresh", None
        elif is_active:
            quality = ("live" if (age or 0) < 1
                       else f"active pool, {age:.1f}h old - UNDER-READ, still burning")
            used_eff = used
        else:
            quality = f"idle since read, {age:.1f}h - a FLOOR, not a figure"
            used_eff = used
        rows.append(dict(pool=k, used=used_eff, fable=e.get("fable"),
                         reset=reset, quality=quality, active=is_active,
                         age=age,
                         hours_to_reset=((reset - now).total_seconds() / 3600.0
                                         if reset else None)))
    return rows


def _runway_hours(used, pph, tokens_per_hour=None):
    """Hours of fleet work left in a pool, from a MEASURED points/hour rate.

    There is deliberately no token-based fallback. Deriving runway from the
    current 5h window divides by a number that is near zero on a fresh window
    -- right after a rotation that produced runways of 5.3 BILLION hours and
    then an OverflowError formatting the exhaustion date. A rotation is
    exactly when this panel matters, so the honest answer when there is no
    measured base is "not yet", not a fabricated one.
    """
    if used is None or not pph:
        return None
    return (100 - used) / pph


def _runway_span(row, pph, tokens_per_hour=None):
    """(low, high) runway hours for one pool.

    They differ only for the ACTIVE pool read more than an hour ago, and the
    gap between them is the point. The row is already labelled UNDER-READ
    because the pool kept burning after the reading; computing runway from
    that reading anyway spends the label and then ignores it. On 2026-09-19
    the panel said the wall was 16h away while the morning digest, decaying
    the same ledger entry forward, said 2h -- a 14h disagreement off one set
    of numbers, with nothing in either output admitting the other existed.

    Neither end is the answer. The LOW end assumes the measured rate held
    through the unobserved hours, which on a quiet overnight runs about four
    times too fast; the HIGH end assumes the pool did not move at all, which
    is false whenever the fleet took a turn. A wide span is not noise to be
    collapsed -- it is the panel saying the meter needs reading.
    """
    hi = _runway_hours(row.get("used"), pph, tokens_per_hour)
    if hi is None:
        return None, None
    age = row.get("age") or 0.0
    if not row.get("active") or age < 1 or not pph:
        return hi, hi
    lo = _runway_hours(min(100.0, row["used"] + age * pph), pph,
                       tokens_per_hour)
    return max(0.0, lo if lo is not None else hi), hi


def _fmt_runway(lo, hi):
    """`~16h` when the ends agree, `~2-16h` when the reading is stale."""
    if hi is None:
        return "?"
    if lo is None or abs(hi - lo) < 1:
        return f"~{hi:.0f}h"
    return f"~{lo:.0f}-{hi:.0f}h"


HISTORY_KEEP = 24     # readings kept per pool; three passes a day covers a week


def _readings(e):
    """Every recorded all-models reading of one pool, oldest first.

    Ledgers written before the history existed hold only the latest reading,
    so fall back to the entry itself.
    """
    out = []
    for r in (e.get("history") or [e]):
        at, used = _parse_dt(r.get("read_at")), r.get("all_models")
        if at is not None and used is not None:
            out.append((at, float(used), r.get("resets") or ""))
    return sorted(out)


def observed_points_per_hour(ledger, active, account_since, now):
    """Quota points/hour, measured off one pool's own meter.

    This is deliberately NOT derived from tokens. A token->point constant has
    to be fitted and goes stale; the meter is the thing that actually stops
    work. A rate spanning a full overnight is far steadier than the current 5h
    window, which on a quiet morning reads a third of the sustained rate and
    projects a runway three times too long.

    The rate is points GAINED over the stint, never `used / hours`. That
    shortcut assumes the pool stood at 0% when the fleet arrived, which is only
    true straight after a reset. Worked example: a pool entered at 59% that
    reads 90% after 17.8h has gained 31 points, ~1.7/h; `used / hours` says
    5.05/h and projects a wall roughly three times too early. So the base is,
    in order of preference:

      1. two readings inside the stint at least 2h apart -- no assumptions;
      2. the last same-week reading from BEFORE the stint, taken to hold
         until the fleet arrived (an idle pool does not climb);
      3. zero, only when the pool's week began inside the 24h before the
         stint, or a reset is known to have landed since the last reading;
      4. otherwise unknowable -- return nothing rather than a number.

    The end of the base is the last READING, not `now`: a stale reading
    divided by a growing clock understates the rate.
    """
    e = (ledger or {}).get(active) or {}
    since = _parse_dt(account_since) if account_since else None
    rs = _readings(e)
    if not rs or since is None:
        return None, None
    end_at, end_used, week = rs[-1]
    same = [r for r in rs if r[2] == week]
    before = [r for r in same if r[0] <= since]
    inside = [r for r in same if r[0] > since]
    week_start = _parse_dt(week)
    if week_start is not None:
        week_start -= datetime.timedelta(days=7)
    reset_seen = any(r[2] != week and _parse_dt(r[2]) is not None
                     and _parse_dt(r[2]) <= since for r in rs)
    two_h = datetime.timedelta(hours=2)
    if len(inside) >= 2 and inside[-1][0] - inside[0][0] >= two_h:
        base_at, base_used = inside[0][0], inside[0][1]
    elif before:
        base_at, base_used = since, before[-1][1]
    elif reset_seen or (week_start is not None
                        and week_start >= since - datetime.timedelta(hours=24)):
        base_at, base_used = since, 0.0
    else:
        return None, None       # re-entered mid-week, entry level never read
    # Clamp the base to this week's reset boundary. `since` is when the fleet
    # ARRIVED on the pool and can predate the reset, because a pool is not
    # rotated off every week -- so branches 2 and 3 above can hand back a base
    # older than the window being measured. A span that crosses a reset
    # averages a post-reset zero into the rate and dilutes it.
    #
    # Measured 2026-09-16: 161.8h of span reported against a week window that
    # had existed for 54.8h. The rate came back 0.38 pts/h against a real 1.13,
    # and the runway 99h against a real ~29h -- an error in the optimistic
    # direction, on the number that decides whether to rotate.
    #
    # Raising the base to the boundary is exact rather than an assumption: the
    # meter reads 0 at the reset by definition.
    if week_start is not None and base_at < week_start:
        base_at, base_used = week_start, 0.0
    hours = (end_at - base_at).total_seconds() / 3600.0
    gained = end_used - base_used
    if hours < 2 or gained <= 0:
        return None, None       # too short a base to extrapolate from
    return gained / hours, hours


def carried_rate(ledger, active, since_map, now):
    """Best measured rate from a pool we are NOT on any more.

    Burn rate is a property of the fleet, not of the pool it bills. For the
    first couple of hours after a rotation the new pool has no base of its
    own, and that is precisely when someone asks how long the new pool lasts.
    Carry the most recent measurable rate forward and SAY it is carried.
    """
    best = None
    for k in (ledger or {}):
        if k == active:
            continue
        pph, base_h = observed_points_per_hour(
            ledger, k, (since_map or {}).get(k), now)
        if pph and (best is None or base_h > best[1]):
            best = (pph, base_h, k)
    return best


def metered_spend_line(days=30, fleet_match="fleet"):
    """Real charged dollars for the fleet workspace, for the estate panel.

    Returns a rendered line. NEVER returns a dollar figure it did not measure:
    every failure path comes back as an explicit "COULD NOT LOOK", because a
    spend check that fails quiet is indistinguishable from a free month, and
    the optimistic reading is the one that gets believed.

    Workspace-level, not per-key. Per-key dollars do not exist in the Admin
    API -- the usage report gives per-key tokens with no money, the cost report
    gives money grouped only by workspace or description. Bryan chose this
    surface on 2026-09-16.
    """
    try:
        import fleet_spend_monitor as fsm
    except Exception as exc:
        return ("  metered API spend: COULD NOT LOOK -- fleet_spend_monitor "
                f"did not import ({exc.__class__.__name__}). Not $0.00.")
    end = datetime.datetime.now(datetime.timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)
    start = end - datetime.timedelta(days=days)
    try:
        key = fsm.read_admin_key()
        names = fsm.workspace_names(key)
        totals = fsm.cost_by_workspace(key, start, end)
    except fsm.CouldNotLook as exc:
        return (f"  metered API spend: COULD NOT LOOK -- {exc} "
                "This is NOT a zero; nothing was measured.")
    except Exception as exc:
        return ("  metered API spend: COULD NOT LOOK -- unexpected "
                f"{exc.__class__.__name__}: {exc}. Not $0.00.")
    total = 0.0
    fleet = 0.0
    for wid, dollars in totals.items():
        label = "(default workspace)" if wid is None else names.get(wid, wid)
        total += dollars
        if fsm.matches_fleet_workspace(label, fleet_match):
            fleet += dollars
    cap = getattr(fsm, "DEFAULT_MONTH_USD", 50.0)
    flag = "  ** OVER THE $%.0f LINE **" % cap if total > cap else ""
    return (f"  metered API spend, last {days}d: {fsm.money(fleet)} fleet "
            f"workspace / {fsm.money(total)} org (cap {fsm.money(cap)}).{flag}\n"
            "  ^ real charged dollars, workspace-level. Separate from the "
            "quota meters above, which never show metered API spend at all.")


def print_estate(ledger, active, now, tokens_per_hour, account_since=None,
                 since_map=None):
    rows = estate_rows(ledger, active, now)
    if not rows:
        return
    pph, base_h = observed_points_per_hour(ledger, active, account_since, now)
    carried_from = None
    if not pph:
        best = carried_rate(ledger, active, since_map, now)
        if best:
            pph, base_h, carried_from = best
    print("\nESTATE - every weekly pool, blended meter (the binding one):\n")
    print(f"  {'POOL':<24}{'USED':>6}{'LEFT':>6}{'FABLE':>7}  "
          f"{'RESETS':<17}{'RUNWAY':>9}  TRUST")
    for r in rows:
        used = "?" if r["used"] is None else f"{r['used']:.0f}%"
        left = "?" if r["used"] is None else f"{100 - r['used']:.0f}%"
        fable = "?" if r["fable"] is None else f"{r['fable']:.0f}%"
        reset = r["reset"].strftime("%a %m-%d %H:%M") if r["reset"] else "?"
        runway = _fmt_runway(*_runway_span(r, pph, tokens_per_hour))
        mark = " <- ACTIVE" if r["active"] else ""
        print(f"  {r['pool']:<24}{used:>6}{left:>6}{fable:>7}  "
              f"{reset:<17}{runway:>9}  {r['quality']}{mark}")
    if pph and carried_from:
        print(f"\n  rate: {pph:.2f} quota points/h, CARRIED OVER from "
              f"{carried_from} (measured there over {base_h:.1f}h). This pool "
              f"has no base of its own yet -- burn rate is a property of the "
              f"fleet, not of the pool it bills, so this is the best estimate "
              f"until the new pool has ~2h of its own.")
    elif pph:
        print(f"\n  rate: {pph:.2f} quota points/h, MEASURED off the active "
              f"pool's own meter over {base_h:.1f}h (spans the overnight). "
              f"Runway = points left / this rate.")
    else:
        print("\n  rate: NOT MEASURABLE yet -- no pool has a 2h base. Runway "
              "is blank on purpose; the 5h window is not a substitute (it "
              "reads near zero on a fresh window and projects centuries).")
    print()
    print(metered_spend_line())
    # The finding this panel exists to produce: does the active pool outlast
    # the next reset, or is there a gap where no pool has room?
    act = next((r for r in rows if r["active"]), None)
    nxt = min((r for r in rows if not r["active"] and r["hours_to_reset"]
               and r["hours_to_reset"] > 0),
              key=lambda r: r["hours_to_reset"], default=None)
    if act and act["used"] is not None and nxt:
        lo_h, hi_h = _runway_span(act, pph, tokens_per_hour)
        if hi_h is None:
            return
        # `now` is UTC-aware; the reset column is rendered local. Printing this
        # one in UTC put the exhaustion 7h after a reset it actually precedes.
        def when(h):
            return ((now + datetime.timedelta(hours=h))
                    .astimezone().strftime("%a %m-%d %H:%M %Z"))
        # Positive means the pool runs out first. `best` takes the optimistic
        # end of the runway, `worst` the pessimistic one; they are equal when
        # the reading is fresh, and then this collapses to the old two cases.
        best = nxt["hours_to_reset"] - hi_h
        worst = nxt["hours_to_reset"] - lo_h
        if best > 0:
            print(f"  ** GAP: active pool exhausts ~{when(hi_h)} at the "
                  f"latest, {best:.1f}h BEFORE {nxt['pool']} resets. Bridge "
                  f"it or slow down. **")
        elif worst > 0:
            print(f"  ** UNRESOLVED: the active pool exhausts somewhere "
                  f"between ~{when(lo_h)} and ~{when(hi_h)}, and "
                  f"{nxt['pool']} resets inside that span. Whether there is a "
                  f"gap at all turns on a reading nobody has taken -- its "
                  f"meter was last read {act['age']:.1f}h ago. **")
        else:
            print(f"  handoff OK: active pool reaches ~{when(lo_h)} even on "
                  f"the pessimistic end, {-worst:.1f}h past "
                  f"{nxt['pool']}'s reset.")


def _mem_to_mb(tok):
    """Parse a `top` MEM/CMPRS cell ('4073M', '1.2G', '512K', '0B')."""
    tok = (tok or "").strip().rstrip("+-")
    if not tok or tok[-1] not in "BKMGT":
        return None
    try:
        n = float(tok[:-1])
    except ValueError:
        return None
    return n * {"B": 1 / 1048576, "K": 1 / 1024, "M": 1, "G": 1024,
                "T": 1048576}[tok[-1]]


def machine_memory(big_mb=1024):
    """Resident + COMPRESSED footprint, read from `top`, never from ps RSS.

    `ps` RSS counts only pages resident in physical memory. macOS compresses
    an idle process's pages, so the processes that hurt a thrashing machine
    most are exactly the ones RSS renders invisible: two Gradle daemons
    holding 6 GB read as 0.09 GB and got reported as harmless (2026-09-09).
    There is no ps column for compressed footprint at all.
    """
    out = {"procs": [], "swap_used_gb": None, "swap_total_gb": None,
           "compressor_gb": None, "free_pct": None}
    try:
        raw = subprocess.run(
            ["top", "-l", "1", "-o", "mem", "-n", "25",
             "-stats", "pid,ppid,command,mem,cmprs"],
            capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return out
    for line in raw.splitlines():
        f = line.split()
        if len(f) < 5 or not f[0].isdigit():
            continue
        mem = _mem_to_mb(f[-2])
        cmprs = _mem_to_mb(f[-1])
        if mem is None:
            continue
        out["procs"].append({"pid": f[0], "ppid": f[1],
                             "cmd": " ".join(f[2:-2]),
                             "mem_mb": mem, "cmprs_mb": cmprs or 0.0})
    try:
        sw = subprocess.run(["sysctl", "-n", "vm.swapusage"],
                            capture_output=True, text=True, timeout=10).stdout
        for key, dest in (("total", "swap_total_gb"), ("used", "swap_used_gb")):
            m = re.search(key + r" = ([\d.]+)M", sw)
            if m:
                out[dest] = float(m.group(1)) / 1024
        # Swap used/total is NOT a pressure signal: macOS sizes the swapfile
        # to demand, so the ratio sits near 100% on a perfectly healthy Mac.
        # Free percentage is the one that means something.
        mp = subprocess.run(["memory_pressure"], capture_output=True,
                            text=True, timeout=20).stdout
        m = re.search(r"free percentage:\s+(\d+)%", mp)
        if m:
            out["free_pct"] = int(m.group(1))
        vm = subprocess.run(["vm_stat"], capture_output=True, text=True,
                            timeout=10).stdout
        m = re.search(r"Pages occupied by compressor:\s+(\d+)", vm)
        if m:
            out["compressor_gb"] = int(m.group(1)) * 16384 / 1073741824
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def print_memory(big_mb=1024):
    """The half of the bill that is not tokens. Nothing else watches this."""
    info = machine_memory(big_mb)
    if not info["procs"]:
        return
    pressure = []
    if info["free_pct"] is not None and info["free_pct"] < 15:
        pressure.append(f"only {info['free_pct']}% of memory free")
    if info["compressor_gb"] and info["compressor_gb"] > 4:
        pressure.append(f"compressor {info['compressor_gb']:.1f} GB "
                        f"(swap {info['swap_used_gb']:.1f} GB used)"
                        if info["swap_used_gb"] else
                        f"compressor {info['compressor_gb']:.1f} GB")
    # A claude session is expected to be large; a build daemon that outlived
    # its build is not, and it is the one nobody owns.
    strays = [p for p in info["procs"]
              if p["mem_mb"] >= big_mb and "/bin/claude" not in p["cmd"]]
    if not pressure and not strays:
        return
    print("\nMACHINE MEMORY (top, includes COMPRESSED - ps rss cannot see it):")
    if pressure:
        print("  under pressure: " + " * ".join(pressure))
    for p in strays[:6]:
        share = (f", {p['cmprs_mb']/p['mem_mb']*100:.0f}% compressed"
                 if p["mem_mb"] else "")
        orph = " ORPHANED(ppid 1)" if p["ppid"] == "1" else ""
        print(f"  {p['mem_mb']/1024:5.2f} GB  pid {p['pid']:<7}"
              f"{p['cmd'][:26]:<26}{share}{orph}")
    if strays:
        print("  ^ non-claude and >= %.0f GB. This is a ONE-SAMPLE reading: it "
              "says how big, never whether it is idle or safe to kill. A "
              "multi-module Gradle assemble sits at 0%% CPU between tasks and "
              "read as idle twice on 2026-09-09 while mid-build. Ask the "
              "owning agent, or read the process's own log, before acting."
              % (big_mb / 1024))


def pools_by_next_reset(ledger):
    """Account keys ordered by which pool resets soonest.

    This is the rotation trigger: the nearer OTHER-account reset is when the
    fleet switches. A pool with no recorded reset sorts last rather than
    raising -- an unknown reset should not be able to win the ordering and
    silently become the trigger.
    """
    far = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)
    def key(item):
        try:
            t = datetime.datetime.fromisoformat(item[1].get("resets") or "")
        except (TypeError, ValueError):
            return far
        return t.astimezone(datetime.timezone.utc) if t.tzinfo else t.astimezone()
    return [k for k, _ in sorted(ledger.items(), key=key)]


def window_burn(path, cutoff, recent_cutoff=None):
    """Sum per-turn usage for turns at or after `cutoff` (an aware datetime).

    `recent_cutoff` (later than `cutoff`) additionally reports the tail of the
    same window in the SAME pass. The tail is what makes prevention possible:
    the 5h window is trailing, so it only crosses the ceiling after the
    rejections have already happened, while the last hour says where it is
    going. Parsing these files twice to learn that would cost more than the
    burn it saves.

    Dedupes on requestId: a transcript writes one record per content block and
    every one repeats the SAME usage object, so summing records counts each
    billed request once per block — 1.9x too high fleet-wide. See
    docs/process/learnings.md, "Every transcript token count we had was ~1.9x
    too high". Do not "simplify" this set away.
    """
    total = 0
    turns = 0
    recent = 0
    by_model = {}
    seen = set()
    try:
        f = open_at_tail(path, cutoff)
    except OSError:
        return (0, 0, {}, 0) if recent_cutoff else (0, 0, {})
    with f:
        for line in f:
            try: o = json.loads(line)
            except Exception: continue
            ts = o.get("timestamp") or ""
            try:
                dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except Exception:
                continue
            if dt < cutoff:
                continue
            msg = o.get("message") or {}
            u = msg.get("usage")
            if not u:
                continue
            rid = o.get("requestId") or msg.get("id")
            if rid is not None:
                if rid in seen:
                    continue
                seen.add(rid)
            turns += 1
            n = (u.get("input_tokens", 0) + u.get("output_tokens", 0)
                 + u.get("cache_creation_input_tokens", 0)
                 + u.get("cache_read_input_tokens", 0))
            total += n
            if recent_cutoff is not None and dt >= recent_cutoff:
                recent += n
            label = model_label(msg.get("model"))
            by_model[label] = by_model.get(label, 0) + n
    if recent_cutoff is not None:
        return total, turns, by_model, recent
    return total, turns, by_model

# ------------------------------------------------------------ window phase
# A trailing window anchored to RUN TIME is not the window the limit measures.
# The account's 5h window has a fixed phase, and a trailing one covers strictly
# MORE past time than the real one: everything between `now - 5h` and the true
# window start is burn the reset has already forgiven. So an unanchored reading
# is an UPPER BOUND, never a measurement.
#
# Measured: a run-time-anchored window raised a BREACH and held the fleet while
# the account's own session meter, covering the real window, sat around half used
# at roughly two thirds elapsed -- a couple of hours of pre-reset burn, counted
# twice. The same proxy had erred the other way earlier that day, and a proxy
# wrong in both directions is uncalibrated, not conservative.
#
# The phase comes from `/usage`, recorded by hand alongside the weekly meter
# (--record-meter ... --session-resets). Everything downstream then says which
# basis it used, because "412M" means two different things on the two bases.
ANCHOR_MAX_TILES = 1      # how many 5h steps we will carry an anchor forward
WINDOW_ANCHORED = "anchored"   # the recorded reset is still ahead of us
WINDOW_TILED = "tiled"         # one step past it, exact unless the fleet went idle
WINDOW_TRAILING = "trailing"   # no usable anchor -- upper bound only
WINDOW_SWITCHED = "since-switch"  # clamped to a /login -- earlier burn is another pool


def session_window(now, anchor_end, window_h=None, max_tiles=None):
    """(start, end, basis) for the 5h window `now` falls inside.

    `anchor_end` is a recorded session-reset instant, or None. The common case
    is that it is in the FUTURE -- the panel prints the upcoming reset -- and
    then the window is exactly [anchor_end - 5h, anchor_end] with nothing to
    infer. Past that we tile forward in 5h steps, which is exact while the
    fleet keeps taking turns and errs toward over-counting if it went idle, so
    we allow one step and no more.

    Falling back to trailing is not a failure mode to hide; it is a different
    and weaker measurement, and the third element says so.
    """
    window_h = WINDOW_H if window_h is None else window_h
    max_tiles = ANCHOR_MAX_TILES if max_tiles is None else max_tiles
    span = datetime.timedelta(hours=window_h)
    if anchor_end is None:
        return now - span, now, WINDOW_TRAILING
    if anchor_end.tzinfo is None:
        anchor_end = anchor_end.astimezone()
    if now < anchor_end:
        return anchor_end - span, anchor_end, WINDOW_ANCHORED
    tiles = int((now - anchor_end) // span) + 1
    if tiles > max_tiles:
        return now - span, now, WINDOW_TRAILING
    end = anchor_end + tiles * span
    return end - span, end, WINDOW_TILED


def meter_crosscheck(entry, window_start, window_end, now, token_frac):
    """Where the ACCOUNT's own session meter says we are, against our proxy.

    Returns (meter_pct, elapsed_frac, projected_pct, note) or None.

    The token total is a proxy and always has been: it sums raw tokens, while
    meter_calibration.py established that the meter is model-weighted. So the
    two can disagree by a lot, and they have: the proxy sat near its ceiling on
    a correctly anchored window while the account meter was around half used at
    roughly two thirds elapsed. A human noticed. Nothing in the instrument did.

    The reading must fall INSIDE the window being measured; a session meter from
    a previous window describes a pool that has since been refilled.
    """
    try:
        read_at = datetime.datetime.fromisoformat(entry["session_read_at"])
        pct = float(entry["session_pct"])
    except (KeyError, TypeError, ValueError):
        return None
    if read_at.tzinfo is None:
        read_at = read_at.astimezone()
    if not (window_start <= read_at <= window_end):
        return None
    span = (window_end - window_start).total_seconds()
    if span <= 0:
        return None
    elapsed = (read_at - window_start).total_seconds() / span
    if elapsed <= 0:
        return None
    projected = pct / elapsed
    note = ""
    # Only one direction is worth a line. The proxy running hot while the real
    # meter is comfortable is a false alarm someone has to chase; the reverse is
    # the proxy being conservative, which is the direction it is built to err.
    if token_frac >= 1.0 and projected < 85:
        note = (f" The account's own session meter disagrees: {pct:.0f}% used at "
                f"{elapsed:.0%} elapsed projects {projected:.0f}% by reset. The "
                f"meter is the instrument that stops work; the token total is a "
                f"raw-token proxy for a model-weighted meter. Re-derive the "
                f"ceiling before acting on this as a wall.")
    return pct, elapsed, projected, note


def clamp_to_account(start, end, basis, account_since):
    """Drop the part of the window that billed to a different pool.

    The 5h limit is PER ACCOUNT, so a /login resets the constraint completely:
    burn from before the switch cannot exhaust the window we are now in. An
    unclamped window carries the old pool's burn against the new one and reads
    near its ceiling on an account that has barely been touched -- the same
    error as the wrong phase, one ledger over.

    `account_since` is when this account was FIRST OBSERVED, which is at or
    after the actual login. So the clamp is conservative in the direction that
    keeps a real wall visible: it can still include a little pre-switch burn,
    never exclude post-switch burn.
    """
    if account_since is None or account_since <= start:
        return start, end, basis
    if account_since >= end:
        return end, end, WINDOW_SWITCHED
    return account_since, end, WINDOW_SWITCHED


def anchor_for(ledger, account):
    """The recorded session reset for the account we are actually billing to.

    Per-account, because the 5h window is per-account: carrying a phase across
    a /login would measure one pool's window against another's burn. An unknown
    account returns None rather than borrowing somebody else's anchor.
    """
    if not account:
        return None
    entry = (ledger or {}).get(account) or {}
    try:
        t = datetime.datetime.fromisoformat(entry.get("session_resets") or "")
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.astimezone()


def verdict_for(fleet_tokens, unprotected_share, headroom, reserve,
                top_burner, rows, basis=WINDOW_ANCHORED):
    """(verdict, detail) for one window reading.

    THE LEVEL DECIDES THE SEVERITY; THE SPLIT ONLY ESCALATES IT.

    Concentration is scale-free -- the identical 61%/39% line prints at 189M
    and at 600M -- so it can never establish that anything is wrong on its own.
    It says WHO is spending, never HOW MUCH IS LEFT. Below the watch line the
    split is reported as context and the verdict stays OK.

    Shipped wrong on 2026-09-01 and caught the same evening: the absolute
    thresholds were added and checked first, but the two share rules were left
    as `elif` fallbacks -- which meant they only ever ran BELOW the watch line,
    exactly where a share is least informative. The watch then cried BREACH at
    189M, 45% of the watch line and 43% of the ceiling, while the window had
    fallen 265M in ninety minutes. That is the original green-through-six-
    exhaustions bug wearing its own fix as a disguise: a share deciding a
    verdict. A BREACH nobody needs to act on is how the next real one gets
    scrolled past.

    A TRAILING window cannot raise a BREACH, however big the number. It counts
    burn the account has already forgiven at its last reset, so it can only
    over-report, and every BREACH it raises asks someone to act on a wall that
    is not there. It still escalates to WATCH, which is the honest reading of
    an upper bound over the line.
    """
    concentrated = unprotected_share >= FLOOR_ENGAGE and headroom < reserve
    # Both weak bases, for opposite reasons: trailing over-covers, switched
    # under-covers. Neither is 5h of this pool's burn, so neither is a wall.
    upper_bound = basis in (WINDOW_TRAILING, WINDOW_SWITCHED)
    basis_note = {
        WINDOW_ANCHORED: "",
        WINDOW_TILED: (" Window carried one step past the last recorded reset; "
                       "exact unless the fleet went idle across the boundary."),
        WINDOW_TRAILING: (" No recorded session reset for this account, so the "
                          "window trails from now and this figure is an UPPER "
                          "BOUND -- it includes burn already forgiven by the "
                          "last reset. Record one with --record-meter "
                          "--session-resets to measure instead of bound."),
        WINDOW_SWITCHED: (" Window clamped to the account switch -- burn before "
                          "the /login billed to a different pool and cannot "
                          "exhaust this one. It therefore covers less than "
                          "5h, so compare it to the ceiling with that in mind."),
    }[basis]
    offender = next((k for k, b in rows if k not in PROTECTED), None)
    split = (f"unprotected work holds {unprotected_share:.0%}, leaving "
             f"{headroom:.0%} against a {reserve:.0%} reserve; "
             f"top unprotected: {offender}.")

    if fleet_tokens >= WINDOW_CEILING_TOKENS:
        return ("WATCH" if upper_bound else "BREACH"), (
            f"{WINDOW_H:g}h window at {fleet_tokens/1e6:.0f}M, past the "
            f"{WINDOW_CEILING_TOKENS/1e6:.0f}M ceiling -- the lowest window we "
            f"have actually been rate-limited at is 442M. "
            f"Top burner: {top_burner}. {split}{basis_note}")

    if fleet_tokens >= WINDOW_WATCH_TOKENS:
        base = (f"{WINDOW_H:g}h window at {fleet_tokens/1e6:.0f}M, past the "
                f"{WINDOW_WATCH_TOKENS/1e6:.0f}M watch line "
                f"({fleet_tokens/WINDOW_CEILING_TOKENS:.0%} of ceiling). "
                f"Top burner: {top_burner}")
        # Concentration escalates a level that already matters, and only there.
        if concentrated:
            return ("WATCH" if upper_bound else "BREACH"), (
                f"{base}. One project is also running away with "
                f"it: {split}{basis_note}")
        return "WATCH", f"{base}. {split}{basis_note}"

    detail = (f"{WINDOW_H:g}h window at {fleet_tokens/1e6:.0f}M, "
              f"{fleet_tokens/WINDOW_WATCH_TOKENS:.0%} of the "
              f"{WINDOW_WATCH_TOKENS/1e6:.0f}M watch line. {split}")
    if concentrated:
        # Worth saying, not worth waking anyone: a concentrated small window is
        # what a single active project looks like, not a threat to the quota.
        detail += (" Concentrated, but the window is small enough that this is "
                   "who is working, not a risk.")
    return "OK", detail + basis_note


# ---------------------------------------------------------- admission control
#
# 2026-09-03: the fleet was rate-limited twice in one day while this script was
# working perfectly. It measured, it woke a human, and the human read it after
# the rejections. Bryan's instruction was "your responsibility is to do what's
# necessary to avoid it", which makes acting part of the job rather than a
# Tier-2 request.
#
# The trailing window CANNOT be the trigger. It reaches the ceiling only after
# five hours of burn that already happened; steering on it is steering by the
# rear-view mirror. The last hour, run forward, is the earliest honest estimate
# of where the window lands.
#
# The lever is CONCURRENCY, never a stop. A peer told to stop is a peer whose
# work Bryan does not get; a peer told to stop fanning out subagents keeps its
# own loop and gives back most of the burn. Floor is never zero.

SOFT_CEILING_FRACTION = 0.70     # of WINDOW_CEILING_TOKENS, on the PROJECTION
RATE_LIMITED_FLOOR = 442_000_000  # lowest window we have actually been rejected at
HOLD_TOP_SHARE = 0.25            # a project big enough to be worth asking alone
HOLD_ALL_SHARE = 0.10            # everyone material, once we are in the danger band
HOLD_COOLDOWN_MIN = 30           # do not re-ask a peer that has just been asked

# Burn is turns x context size, and until 2026-09-04 this script measured only
# turns. That is half the equation and, on the day the fleet was rejected, the
# wrong half: 100% of the burn came from sessions alive 8+ hours and 71% from
# sessions over 150k context. Holding fan-out does nothing about a session that
# pays 200k to answer "ok" -- the fan-out lever was pulled, complied with, and
# the limit was hit anyway.
#
# The second lever is the peer's own context, and only the peer can pull it.
# The gate is that it must still be TAKING turns: clearing an idle session buys
# nothing and costs the turn that wakes it.
CLEAR_CONTEXT_TOKENS = 150_000   # a turn at this size is expensive whatever it does
CLEAR_MIN_RECENT_TURNS = 3       # still active -- otherwise the ask is the only cost
CLEAR_COOLDOWN_MIN = 90          # a cleared session needs room to grow back


def clear_targets(ctx_rows, level, threshold=None, min_turns=None):
    """Who should clear or compact, heaviest context first.

    No protection list. Context size is not a claim on the window the way
    fan-out is -- a protected project's mature session spends the same
    per-turn as anyone else's, and clearing it does not cost Bryan the work.
    """
    threshold = CLEAR_CONTEXT_TOKENS if threshold is None else threshold
    min_turns = CLEAR_MIN_RECENT_TURNS if min_turns is None else min_turns
    if level == "clear":
        return []
    ordered = sorted(ctx_rows.items(), key=lambda kv: -kv[1]["context"])
    return [k for k, b in ordered
            if b["context"] >= threshold and b["recent_turns"] >= min_turns]


def projected_window(recent_tokens, recent_hours, window_hours):
    """Where the trailing window lands if the last `recent_hours` continue.

    Deliberately naive. A smarter projection would need a burn model nobody
    has, and the failure this exists to prevent is not subtlety -- it is being
    told about the wall after hitting it.
    """
    if recent_hours <= 0:
        return 0
    return int(recent_tokens / recent_hours * window_hours)


# The live 5h meter is the instrument that actually stops work, and the token
# projection is a model of it against an ASSUMED ceiling. 2026-10-23 00:00 PT the
# model said 202% of ceiling (hold-all) while the account's own meter read 23%,
# and a peer was throttled on the model's say-so. When a fresh meter reading
# exists it decides admission; the projection is demoted to an estimate.
#
# Thresholds mirror the token path's intent, translated to the meter's scale:
# hold-top starts at SOFT_CEILING_FRACTION of the limit (the same 70% the
# projection arm uses); hold-all at METER_HOLD_ALL_PCT, close enough to the wall
# that rejection is a few turns away. Unlike the projection this is a present
# reading, not a run-forward, so it cannot see acceleration; that is the price
# of not being wrong by 180 points.
METER_HOLD_TOP_PCT = SOFT_CEILING_FRACTION * 100
METER_HOLD_ALL_PCT = 90.0
# Meter and token estimate this far apart (percentage points) get called out on
# the output line instead of left for a human to adjudicate.
METER_DISAGREE_PP = 40.0

METER_LIVE, METER_STALE, METER_MISSING = "live", "stale", "missing"


def _iso_local(epoch):
    return datetime.datetime.fromtimestamp(epoch).astimezone().isoformat(
        timespec="seconds")


def read_live_meter(path, now_epoch, max_age_s):
    """The status-bar 5h reading, in three states -- never a silent empty.

    live    -> state "live" with pct, resets_at (epoch or None), age_s
    stale   -> reading exists but is older than max_age_s (same rule as the
               weekly meter's --from-statusline refusal)
    missing -> file absent, unreadable, or carries no five_hour percentage
    """
    try:
        with open(path) as fh:
            data = json.load(fh)
        five = data.get("five_hour") or {}
        pct = five.get("used_percentage")
        captured = data.get("captured_at")
        if pct is None or captured is None:
            return {"state": METER_MISSING, "why": "no five_hour reading in file"}
        age = now_epoch - float(captured)
        base = {"pct": float(pct), "resets_at": five.get("resets_at"),
                "age_s": age}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        return {"state": METER_MISSING, "why": str(exc)}
    base["state"] = METER_LIVE if age <= max_age_s else METER_STALE
    return base


def meter_admission(pct):
    """clear | hold-top | hold-all from the live meter percentage."""
    if pct >= METER_HOLD_ALL_PCT:
        return "hold-all"
    if pct >= METER_HOLD_TOP_PCT:
        return "hold-top"
    return "clear"


def meter_line(meter, projected_frac, level, resets_text=""):
    """The one admission line: live meter first, token model labelled estimate."""
    est = f"token estimate: {projected_frac:.0%} of modelled ceiling"
    if meter and meter.get("state") == METER_LIVE:
        at = f", resets {resets_text}" if resets_text else ""
        line = (f"5h meter: {meter['pct']:.0f}% (live{at}) · {est} · "
                f"admission: {level}")
        gap = abs(meter["pct"] - projected_frac * 100)
        if gap >= METER_DISAGREE_PP:
            line += f" · estimate and meter disagree by {gap:.0f} pts, trust the meter"
        return line
    if meter and meter.get("state") == METER_STALE:
        why = f"reading {meter['age_s'] / 60:.0f} min old"
    else:
        why = (meter or {}).get("why", "no reading")
    return (f"5h meter unavailable ({why}) — estimate only · {est} · "
            f"admission: {level} (from the estimate)")


def admission_level(window_tokens, projected, ceiling=None, floor=None,
                    basis=WINDOW_ANCHORED, meter_pct=None):
    """clear | hold-top | hold-all.

    A fresh live meter reading (`meter_pct`) decides on its own; the token
    arms below are the fallback when the meter is stale or missing.

    Two independent ways in, because they catch different shapes. `projected`
    catches a fleet that is accelerating and has not arrived yet -- the case
    that is still preventable. `window_tokens` catches one that is already in
    the band where we have been rejected before, however it got there.

    Only the `projected` arm survives an unanchored window. The projection runs
    the LAST HOUR forward and so does not care where the window's phase falls;
    `window_tokens` on a trailing basis is an upper bound, and holding the whole
    fleet on an upper bound throttles real work to avoid an imaginary wall. That
    is what fired here -- hold-all at a reading hours wide of the account's own
    meter.
    """
    if meter_pct is not None:
        return meter_admission(meter_pct)
    ceiling = WINDOW_CEILING_TOKENS if ceiling is None else ceiling
    floor = RATE_LIMITED_FLOOR if floor is None else floor
    measured = basis not in (WINDOW_TRAILING, WINDOW_SWITCHED)
    if (measured and window_tokens >= floor) or projected >= ceiling:
        return "hold-all"
    if projected >= SOFT_CEILING_FRACTION * ceiling:
        return "hold-top"
    return "clear"


def window_phrase(basis, window_h=None):
    """How to name the window in a message sent to a peer.

    A peer asked to hold deserves to know whether the number behind the ask is
    measured or bounded. "The trailing 5h window" was printed on every basis,
    which made an upper bound read as a reading.
    """
    window_h = WINDOW_H if window_h is None else window_h
    return {
        WINDOW_ANCHORED: f"The account's {window_h:g}h window",
        WINDOW_TILED: f"The {window_h:g}h window (carried past the last recorded reset)",
        WINDOW_TRAILING: f"The trailing {window_h:g}h window (an upper bound -- no recorded reset)",
        WINDOW_SWITCHED: "The window since the account switch (under {:g}h)".format(window_h),
    }[basis]


def hold_targets(rows, level, protected=None):
    """Who gets asked, in descending share.

    Protection arbitrates the SPLIT, and it stops applying once the ABSOLUTE
    ceiling is the binding constraint. In the soft band there is a choice about
    whose fan-out to trim, and protected work should not be the one trimmed. In
    the rejection band there is no such choice: the limit is per-account and
    machine-wide, so a protected project that keeps fanning out is not
    defending its own goal -- it is spending the window that blocks itself.
    Exempting it there would protect the label and lose the work.
    """
    protected = PROTECTED if protected is None else protected
    if level == "clear":
        return []

    # Target on the RECENT share, not the window share. The hold is about burn
    # that has not happened yet, and the two disagree exactly when it matters:
    # on 2026-09-03 peer-alpha was 3% of the 5h window and 11% of the last
    # hour, because it had only just started. A project that begins fanning out
    # now carries a small window share for hours -- which is the whole period
    # in which asking it would have helped.
    def weight(b):
        return max(b.get("recent_share", 0), b.get("share", 0))

    ordered = sorted(rows, key=lambda kv: -weight(kv[1]))
    if level == "hold-top":
        out = [k for k, b in ordered
               if k not in protected and weight(b) >= HOLD_TOP_SHARE]
        return out[:1]
    return [k for k, b in ordered if weight(b) >= HOLD_ALL_SHARE]


def acked_recently(hold, now_iso, quiet_min=None):
    """Has this peer already said it has nothing further to give?

    An ack is not compliance theatre -- it is a peer reporting that the lever
    does not exist on its side. Re-asking anyway is how a channel gets ignored.
    It expires, because "nothing to cut" is a statement about right now.
    """
    quiet_min = ACK_QUIET_MIN if quiet_min is None else quiet_min
    age = _mins_between((hold or {}).get("acked_at", ""), now_iso)
    return age is not None and age < quiet_min


def holds_to_send(targets, prev_holds, now_iso, cooldown_min=None):
    """(to_ask, to_release), given who is already holding.

    Releasing matters as much as asking. A hold with no release is a permanent
    throttle that nobody remembers setting -- the fleet quietly gets slower and
    the reason is three weeks in a state file.
    """
    cooldown_min = HOLD_COOLDOWN_MIN if cooldown_min is None else cooldown_min
    prev_holds = prev_holds or {}
    ask = []
    for k in targets:
        if acked_recently(prev_holds.get(k), now_iso):
            continue
        age = _mins_between(prev_holds.get(k, {}).get("at", ""), now_iso)
        if age is None or age >= cooldown_min:
            ask.append(k)
    release = [k for k in prev_holds if k not in targets]
    return ask, release


def _mins_between(then_iso, now_iso):
    if not then_iso:
        return None
    try:
        a = datetime.datetime.fromisoformat(then_iso)
        b = datetime.datetime.fromisoformat(now_iso)
    except Exception:
        return None
    return (b - a).total_seconds() / 60.0


def peer_stable_ids():
    """project key -> stable_id, from the hive's own registry.

    Matched on the cwd, and a worktree maps to its project: a peer working in
    project-alpha/worktrees/... is still that project's burn.
    """
    if not HIVE_PEERS:
        hive_unreadable("peer lookup")
        return {}
    try:
        raw = subprocess.run(
            ["curl", "-s", "-m", "5", "-X", "POST",
             HIVE_PEERS,
             "-H", "content-type: application/json",
             "-d", json.dumps({"scope": "machine"})],
            capture_output=True, text=True, timeout=10).stdout
        peers = json.loads(raw)
    except Exception:
        return {}
    out = {}
    for p in peers:
        cwd = p.get("cwd") or ""
        sid = p.get("stable_id")
        if not cwd or not sid:
            continue
        parts = [x for x in cwd.split("/dev/", 1)[-1].split("/") if x]
        if parts:
            out.setdefault(parts[0], sid)
    return out


def send_hold(stable_id, text):
    if not HIVE:
        hive_unreadable("hold message")
        return False
    try:
        subprocess.run(
            ["curl", "-s", "-m", "5", "-X", "POST", HIVE,
             "-H", "content-type: application/json",
             "-d", json.dumps({"from_id": "budget-watch",
                               "to_stable_id": stable_id, "text": text})],
            capture_output=True, timeout=10)
        return True
    except Exception:
        return False


def main():
    now = datetime.datetime.now(datetime.timezone.utc)

    # The previous state is read BEFORE the scan, not after: it carries the
    # recorded session-reset instant, and that decides which five hours we are
    # even measuring. Reading it afterwards is how the window came to be
    # anchored to run time -- the only anchor available at that point.
    prev = {}
    try:
        with open(STATE) as f:
            prev = json.load(f)
    except (OSError, ValueError):
        pass

    acct = active_account()
    ledger = dict(prev.get("meters") or {})
    if RECORD_METER:
        e = dict(ledger.get(RECORD_METER) or {})
        e["read_at"] = now.astimezone().isoformat(timespec="seconds")
        if METER_ALL is not None: e["all_models"] = METER_ALL
        if METER_FABLE is not None: e["fable"] = METER_FABLE
        if METER_RESETS: e["resets"] = METER_RESETS
        if SESSION_RESETS: e["session_resets"] = SESSION_RESETS
        if SESSION_PCT is not None:
            e["session_pct"] = SESSION_PCT
            e["session_read_at"] = now.astimezone().isoformat(timespec="seconds")
        if METER_ALL is not None:
            # The rate needs the level the pool stood at when a stint began,
            # and the latest reading alone overwrites exactly that.
            hist = list(e.get("history") or [])
            hist.append({"read_at": e["read_at"], "all_models": METER_ALL,
                         "resets": e.get("resets", "")})
            e["history"] = hist[-HISTORY_KEEP:]
        ledger[RECORD_METER] = e

    cutoff, window_end, basis = session_window(now, anchor_for(ledger, acct))

    # A /login resets the 5h constraint outright, so burn from before it belongs
    # to a pool we have left. `account_since` is the first run that saw this
    # account -- at or after the login, so the clamp never hides post-switch
    # burn. It is stored per account rather than as a single timestamp, so a
    # rotation BACK does not inherit the previous stint's start.
    since = dict(prev.get("account_since") or {})
    if acct and acct not in since:
        since[acct] = now.astimezone().isoformat(timespec="seconds")
    try:
        acct_since = datetime.datetime.fromisoformat(since.get(acct) or "")
    except (TypeError, ValueError):
        acct_since = None
    if acct_since is not None and acct_since.tzinfo is None:
        acct_since = acct_since.astimezone()
    cutoff, window_end, basis = clamp_to_account(cutoff, window_end, basis,
                                                 acct_since)

    # Walk EVERY project dir, not just running sessions. A session that has since
    # been killed still spent the window's tokens, and a subagent's transcript
    # outlives the turn that launched it — counting only live cwds is how the
    # heaviest consumer stays invisible.
    per_project = {}
    per_context = {}
    fleet_by_model = {}
    recent_cutoff = now - datetime.timedelta(hours=RECENT_H)
    for d in glob.glob(os.path.join(PROJ, "*")):
        if not os.path.isdir(d):
            continue
        key = project_of(d)
        for tp in transcripts_under(d):
            # cheap skip: a file untouched since the cutoff has nothing in window
            try:
                if datetime.datetime.fromtimestamp(
                        os.path.getmtime(tp), datetime.timezone.utc) < cutoff:
                    continue
            except OSError:
                continue
            tok, turns, by_model, recent = window_burn(tp, cutoff, recent_cutoff)
            if not tok:
                continue
            b = per_project.setdefault(key, {"tokens": 0, "turns": 0, "files": 0,
                                             "recent": 0})
            b["tokens"] += tok
            b["turns"] += turns
            b["files"] += 1
            b["recent"] += recent
            for label, n in by_model.items():
                fleet_by_model[label] = fleet_by_model.get(label, 0) + n
        # Context size, per project, from its heaviest live session. Separate
        # pass because it wants main-agent transcripts only and the last turn
        # rather than the window.
        for mp in main_transcripts(d):
            ctx, rt = session_context(mp, recent_cutoff)
            if not ctx:
                continue
            e = per_context.setdefault(key, {"context": 0, "recent_turns": 0})
            if ctx > e["context"]:
                e["context"] = ctx
            e["recent_turns"] += rt

    fleet = sum(b["tokens"] for b in per_project.values()) or 1
    fleet_tokens = sum(b["tokens"] for b in per_project.values())
    rows = sorted(per_project.items(), key=lambda kv: -kv[1]["tokens"])
    top_burner = rows[0][0] if rows else "nobody"
    recent_fleet = sum(b.get("recent", 0) for b in per_project.values()) or 1
    for _, b in rows:
        b["share"] = b["tokens"] / fleet
        b["recent_share"] = b.get("recent", 0) / recent_fleet

    # ---- verdict -------------------------------------------------------
    # Contention exists only when the protected reserve cannot be met out of
    # what the unprotected projects are leaving unspent.
    reserve = sum(PROTECTED.values())
    unprotected = sum(b["tokens"] for k, b in per_project.items() if k not in PROTECTED)
    unprotected_share = unprotected / fleet
    headroom = 1.0 - unprotected_share          # what protected work could still take

    top = rows[0] if rows else None
    verdict, detail = verdict_for(fleet_tokens, unprotected_share, headroom,
                                  reserve, top_burner, rows, basis)

    # Check the proxy against the only instrument that can actually stop work.
    cross = meter_crosscheck((ledger.get(acct) or {}), cutoff, window_end, now,
                             fleet_tokens / WINDOW_CEILING_TOKENS)
    if cross and cross[3]:
        detail += cross[3]

    out = {
        "checked_at": now.astimezone().isoformat(timespec="seconds"),
        "window_hours": WINDOW_H,
        # Which five hours, and on what authority. A bare token total is not
        # readable without them -- the same 412M is a breach on one basis and
        # two hours of double-counting on the other.
        "window_basis": basis,
        "account_since": since,
        # The account meter's own reading for this same window, when one was
        # taken inside it. Present so a disagreement between the proxy and the
        # authority is a recorded number rather than a human's recollection.
        "session_meter": (None if not cross else {
            "pct": cross[0], "elapsed": round(cross[1], 4),
            "projects_to_pct": round(cross[2], 1)}),
        "window_start": cutoff.astimezone().isoformat(timespec="seconds"),
        "window_end": window_end.astimezone().isoformat(timespec="seconds"),
        "fleet_tokens": fleet,
        "reserve": reserve,
        "unprotected_share": round(unprotected_share, 4),
        "headroom": round(headroom, 4),
        "verdict": verdict,
        "detail": detail,
        "projects": [
            # `recent` belongs in the state file, not only in the hold maths.
            # The 5h window and the last hour disagree exactly when a hold is
            # being decided, and a reader who can only see the window cannot
            # tell whether a hold is working -- which is the one question the
            # state file exists to answer.
            {"project": k, "tokens": b["tokens"], "turns": b["turns"],
             "share": round(b["share"], 4),
             "recent": b.get("recent", 0),
             "recent_share": round(b.get("recent_share", 0), 4),
             "protected": k in PROTECTED}
            for k, b in rows
        ],
    }

    # carry the standing decision forward, or replace it when --decide is passed
    if DECIDE:
        decision = {"text": DECIDE,
                    "at": now.astimezone().isoformat(timespec="seconds"),
                    "share": round(unprotected_share, 4),
                    "tokens": fleet_tokens}
    else:
        decision = carry_decision(prev.get("decision") or None, verdict, now)
    out["decision"] = decision

    # WHICH POOL did this measure? Raw tokens are meaningless without it: a
    # reading either side of a /login belongs to two different pools and must
    # never be read as one series.
    out["account"] = acct
    switched = account_changed(prev.get("account"), acct)
    out["account_switched"] = switched

    # WHICH MODEL spent it? Each family is metered separately, so a fleet can
    # exhaust one sub-meter with the others idle.
    out["by_model"] = dict(sorted(fleet_by_model.items(), key=lambda kv: -kv[1]))

    out["meters"] = ledger

    # ---- admission control --------------------------------------------
    # Detection was never the gap. This is the part that keeps the fleet out
    # of the 5h limit instead of narrating the arrival.
    recent_tokens = sum(b.get("recent", 0) for b in per_project.values())
    projected = projected_window(recent_tokens, RECENT_H, WINDOW_H)
    # The live meter decides when it is fresh. --from-statusline / --session-pct
    # already supplied one; otherwise read the status-bar file ourselves.
    if SESSION_PCT is not None:
        meter = {"state": METER_LIVE, "pct": float(SESSION_PCT), "age_s": 0}
        meter_resets = SESSION_RESETS or ""
    else:
        meter = read_live_meter(STATUSLINE_FILE, time.time(), STATUSLINE_MAX_AGE_S)
        _r = meter.get("resets_at")
        meter_resets = _iso_local(_r) if _r else ""
    meter_resets = meter_resets[11:16] if "T" in meter_resets else meter_resets
    level = admission_level(
        fleet_tokens, projected, basis=basis,
        meter_pct=meter["pct"] if meter["state"] == METER_LIVE else None)
    targets = hold_targets(rows, level)
    now_iso = now.astimezone().isoformat(timespec="seconds")
    prev_holds = dict(prev.get("holds") or {})
    ask, release = holds_to_send(targets, prev_holds, now_iso)

    out["recent_tokens"] = recent_tokens
    out["recent_hours"] = RECENT_H
    out["projected_window"] = projected
    out["admission_level"] = level
    out["meter_state"] = meter["state"]
    if meter["state"] == METER_LIVE:
        out["meter_pct"] = meter["pct"]

    holds = dict(prev_holds)
    if ACK_HOLD:
        e = dict(holds.get(ACK_HOLD) or {})
        e["acked_at"] = now_iso
        if ACK_REASON:
            e["ack_reason"] = ACK_REASON
        holds[ACK_HOLD] = e
        ask = [k for k in ask if k != ACK_HOLD]
        release = [k for k in release if k != ACK_HOLD]
    if ENFORCE and (ask or release):
        ids = peer_stable_ids()
        for k in ask:
            sid = ids.get(k)
            if not sid:
                continue
            share = next((b["share"] for kk, b in rows if kk == k), 0)
            text = (
                f"[budget-watch] HOLD SUBAGENT FAN-OUT. {window_phrase(basis)} "
                f"is at {fleet_tokens/1e6:.0f}M and the "
                f"last {RECENT_H:g}h projects it to {projected/1e6:.0f}M "
                f"against a {WINDOW_CEILING_TOKENS/1e6:.0f}M ceiling; we have "
                f"been rate-limited at {RATE_LIMITED_FLOOR/1e6:.0f}M. You are "
                f"{share:.0%} of fleet burn.\n\n"
                f"Keep working — this is not a stop. Run your own loop and "
                f"stop dispatching parallel subagents until you hear "
                f"otherwise; serialize what you would have fanned out, and "
                f"put anything mechanical on a cheaper model. Hitting the "
                f"limit blocks every session on the machine including yours, "
                f"which costs more than running serially does."
            )
            if send_hold(sid, text):
                holds[k] = {"at": now_iso, "level": level,
                            "share": round(share, 4)}
        for k in release:
            sid = ids.get(k)
            if sid:
                send_hold(sid, (
                    f"[budget-watch] HOLD LIFTED. {window_phrase(basis)} "
                    f"is at {fleet_tokens/1e6:.0f}M, "
                    f"projecting {projected/1e6:.0f}M. Fan out again as you "
                    f"normally would."))
            holds.pop(k, None)
    out["holds"] = holds

    # ---- the other half of burn ---------------------------------------
    ctargets = clear_targets(per_context, level)
    prev_clears = dict(prev.get("clears") or {})
    clears = dict(prev_clears)
    to_clear = []
    for k in ctargets:
        age = _mins_between(prev_clears.get(k, {}).get("at", ""), now_iso)
        if age is None or age >= CLEAR_COOLDOWN_MIN:
            to_clear.append(k)
    if ENFORCE and to_clear:
        ids = peer_stable_ids()
        for k in to_clear:
            sid = ids.get(k)
            if not sid:
                continue
            ctx = per_context[k]["context"]
            text = (
                f"[budget-watch] SHRINK YOUR CONTEXT. Your session is carrying "
                f"~{ctx/1000:.0f}k tokens and you pay all of it on every turn, "
                f"including the turns that do nothing. {window_phrase(basis)} "
                f"is at {fleet_tokens/1e6:.0f}M against a "
                f"{WINDOW_CEILING_TOKENS/1e6:.0f}M ceiling.\n\n"
                f"At a real task boundary, /clear. Mid-task, /compact. Either "
                f"is a few seconds and cuts your per-turn cost by most of "
                f"that {ctx/1000:.0f}k. This is not a stop and it is not a "
                f"hold on fan-out — it is the other half of the bill."
            )
            if send_hold(sid, text):
                clears[k] = {"at": now_iso, "context": ctx,
                             "recent_turns": per_context[k]["recent_turns"]}
    for k in list(clears):
        if k not in ctargets:
            clears.pop(k, None)
    out["clears"] = clears
    out["contexts"] = [
        {"project": k, "context": v["context"],
         "recent_turns": v["recent_turns"]}
        for k, v in sorted(per_context.items(), key=lambda kv: -kv[1]["context"])
    ]

    def _mins_since(iso):
        try:
            t = datetime.datetime.fromisoformat(iso)
            return (now - t.astimezone(datetime.timezone.utc)).total_seconds() / 60
        except (ValueError, TypeError):
            return None

    should_wake = False
    if verdict == "BREACH" and not DECIDE:
        if decision:
            # A standing decision silences the wake until the picture actually
            # changes. Silence is the POINT -- re-asking a question already
            # answered is what trains a human to ignore the channel.
            age = _mins_since(decision.get("at", ""))
            worsened = worsened_since(decision, unprotected_share, fleet_tokens)
            aged_out = aged_into_a_question(
                decision, age, fleet_tokens,
                now.astimezone().isoformat(timespec="seconds"))
            should_wake = wake_now(worsened, aged_out,
                                   _mins_since(prev.get("woke_at", "")))
        elif prev.get("verdict") != "BREACH":
            should_wake = True                      # newly breached
        else:
            age = _mins_since(prev.get("woke_at", ""))
            should_wake = age is None or age >= REWAKE_MINUTES
    out["woke_at"] = (now.astimezone().isoformat(timespec="seconds")
                      if should_wake else prev.get("woke_at", ""))

    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE, "w") as f:
            json.dump(out, f, indent=2)
    except OSError:
        pass

    if AS_JSON:
        print(json.dumps(out, indent=2))
    else:
        basis_label = {WINDOW_ANCHORED: "account 5h window",
                       WINDOW_TILED: "5h window, carried past last recorded reset",
                       WINDOW_TRAILING: "trailing 5h — UPPER BOUND, no recorded reset",
                       WINDOW_SWITCHED: "since the account switch — under 5h, other pool excluded"}[basis]
        print(f"Rolling burn — {basis_label}: "
              f"{cutoff.astimezone().strftime('%Y-%m-%d %H:%M')} → "
              f"{window_end.astimezone().strftime('%H:%M')}\n")
        print(f"{'TOKENS':>14}  {'TURNS':>6}  {'SHARE':>6}  PROJECT")
        print("-" * 66)
        for k, b in rows:
            mark = "*" if k in PROTECTED else " "
            print(f"{b['tokens']:>14,}  {b['turns']:>6,}  {b['share']:>5.0%}  {mark}{k}")
        print("-" * 66)
        print(f"{fleet:>14,}  {sum(b['turns'] for _, b in rows):>6,}         "
              f"fleet total  (* = protected)\n")
        if out["by_model"]:
            split = " · ".join(f"{m} {n/1e6:.0f}M ({n/fleet:.0%})"
                               for m, n in list(out["by_model"].items())[:5])
            print(f"by model: {split}\n")
        print(f"account: {acct or 'UNREADABLE'}"
              + ("  ** SWITCHED since the last run — the series is broken, do "
                 "not compare across it **" if switched else ""))
        if ledger:
            print_estate(ledger, acct, now,
                         fleet / WINDOW_H if WINDOW_H else 0,
                         (out.get('account_since') or {}).get(acct),
                         since_map=out.get('account_since'))
        print_memory()
        # Context sizes, always printed. Burn is turns x context and the
        # table above only shows turns; a reader who cannot see the multiplier
        # cannot tell an expensive fleet from a busy one.
        big = [c for c in out["contexts"]
               if c["context"] >= CLEAR_CONTEXT_TOKENS and "/" not in c["project"]
               and not c["project"].startswith("-")]
        if big:
            print("context per turn (the other half of the bill):")
            for c in big[:6]:
                flag = " ← still taking turns" if c["recent_turns"] else ""
                print(f"  {c['project']:<28} {c['context']/1000:>6.0f}k"
                      f"  {c['recent_turns']:>3} turns/{RECENT_H:g}h{flag}")
            print()
        print(meter_line(meter, projected / WINDOW_CEILING_TOKENS, level,
                         meter_resets))
        print(f"last {RECENT_H:g}h: {recent_tokens/1e6:.0f}M — projects the "
              f"{WINDOW_H:g}h window to {projected/1e6:.0f}M (token estimate)")
        if holds:
            print("holding: " + ", ".join(
                f"{k} (since {v.get('at','?')[11:16]}"
                + (f", acked: {v.get('ack_reason') or 'nothing left to cut'}"
                   if v.get("acked_at") else "") + ")"
                for k, v in holds.items()))
        print()
        print(f"verdict: {verdict}" + (f" — {detail}" if detail else ""))
        if PROTECTED_WARNING:
            # Loud, because the fallback silently under-protects: a project that
            # should hold a reserve reads as unprotected and the split verdict
            # looks better than the truth.
            print(f"WARNING: protected-projects config not loaded "
                  f"({PROTECTED_WARNING}) — running with "
                  f"{sorted(PROTECTED)} only.")
        if decision:
            print(f"standing decision ({decision['at']}, at "
                  f"{decision['share']:.0%}): {decision['text']}")

    if NOTIFY and verdict == "BREACH":
        subprocess.run(["osascript", "-e",
                        f'display notification "{detail}" with title "Fleet budget BREACH"'],
                       capture_output=True)

    if WAKE and should_wake:
        split = " · ".join(f"{k} {b['share']:.0%}" for k, b in rows[:4])
        if decision:
            why = (f"Standing decision from {decision['at']} at "
                   f"{decision['share']:.0%}: \"{decision['text']}\". "
                   f"It is now {unprotected_share:.0%} — amend or re-affirm that call, "
                   f"do not make it from scratch.")
        else:
            why = ("Decide whether to throttle the top unprotected project or let it "
                   "run, then record it with --decide so this stops re-asking.")
        text = (f"[budget-watch] BREACH on the trailing {WINDOW_H:g}h window. {detail}. "
                f"Split: {split}. "
                f"This is the {WINDOW_H:g}h session-limit window, not the weekly meter. "
                f"{why} State: {STATE}")
        if not HIVE:
            hive_unreadable("breach wake")
        else:
            try:
                subprocess.run(
                    ["curl", "-s", "-m", "5", "-X", "POST", HIVE,
                     "-H", "content-type: application/json",
                     "-d", json.dumps({"from_id": "budget-watch",
                                       "to_stable_id": TEAM_LEAD_STABLE_ID,
                                       "text": text})],
                    capture_output=True)
            except Exception:
                pass

    return 2 if verdict == "BREACH" else 0

if __name__ == "__main__":
    sys.exit(main())
