#!/usr/bin/env python3
"""Deploy fleet_healthcheck.py to the boot disk and schedule it.

Run this from an interactive session (which CAN read /Volumes/Data) whenever
the checker or the registry changes. It does three things:

  1. copies fleet_healthcheck.py to ~/Library/Application Support/team-lead/,
     because a launchd-invoked Apple interpreter cannot open a file on the
     secondary volume at all (verified 2026-08-11);
  2. generates healthcheck-config.json there -- infra checks inline below, one
     session check per respawn:true registry entry, plus any local overlay.
     The tunnel hostnames, the message brokers' addresses and logs, and every
     launchd job label are read from the `local:` block of registry.yaml (see
     scripts/local_config.py), and the run stops if that block cannot be read.
     Other ports are still inline below;
  3. installs a LaunchAgent that runs it three times a day.

Project names live only in the generated config on the boot disk, never in this
repo -- ai-team-lead is public.

Usage:
    python3 scripts/install_healthcheck.py            # deploy + schedule
    python3 scripts/install_healthcheck.py --no-agent # deploy config only
"""

import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_config  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "scripts", "fleet_healthcheck.py")
GUARD_SRC = os.path.join(REPO, "scripts", "fleet_guard.py")
ROTATE_SRC = os.path.join(REPO, "scripts", "rotate_fleet_logs.py")
LOCAL_CONFIG_SRC = os.path.join(REPO, "scripts", "local_config.py")
REGISTRY = os.path.join(REPO, "registry.yaml")

HOME = os.path.expanduser("~")

# Boot-disk deploy root, shared by every launchd-run thing in this fleet.
#
# "Put it in $HOME" is NOT sufficient on this machine: ~/.claude, ~/.config,
# ~/.local and ~/.bun are each a symlink into /Volumes/Data, and a launchd-
# invoked Apple-signed binary is denied every operation on that volume -- exec,
# read, even a stat. /opt is genuinely disk3s5, is not shadowed by a symlink
# anyone might repoint later, and matches where /opt/homebrew already lives.
#
# It needs one manual step, because /opt is root-owned:
#     sudo mkdir -p /opt/fleet && sudo chown "$USER":admin /opt/fleet
# Until that exists we fall back to ~/Library/Application Support/team-lead,
# which is real boot disk too -- just a stranger home for executables.
PREFERRED_ROOT = "/opt/fleet"
FALLBACK_ROOT = os.path.join(HOME, "Library", "Application Support", "team-lead")


def deploy_root():
    if os.path.isdir(PREFERRED_ROOT) and os.access(PREFERRED_ROOT, os.W_OK):
        return PREFERRED_ROOT
    print(f"  ! {PREFERRED_ROOT} not writable -- deploying to {FALLBACK_ROOT}")
    print(f"  ! to use it: sudo mkdir -p {PREFERRED_ROOT} && "
          f'sudo chown "$USER":admin {PREFERRED_ROOT}')
    return FALLBACK_ROOT


STATE_DIR = deploy_root()
DEST = os.path.join(STATE_DIR, "fleet_healthcheck.py")
GUARD_DEST = os.path.join(STATE_DIR, "fleet_guard.py")
CONFIG = os.path.join(STATE_DIR, "healthcheck-config.json")
# The deployed scripts cannot read the registry's volume under launchd, so the
# local values they need are copied beside them, with the module that reads them.
LOCAL_CONFIG_DEST = os.path.join(STATE_DIR, "local_config.py")
LOCAL_VALUES_DEST = os.path.join(STATE_DIR, local_config.DEPLOYED_NAME)
DEPLOYED_LOCAL_KEYS = ("hive_url", "session_tmp_dir")
# The deployed scripts also need the checkout's own path: the guard to restart
# the monitor loops, the checker to probe the volume the checkout is on. It is
# worked out here, as the physical path, and written beside the keys above.
REPO_ROOT = os.path.realpath(REPO)


def linked_worktree(repo):
    """True when `repo` is a linked git worktree: its `.git` is a file."""
    return os.path.isfile(os.path.join(repo, ".git"))


OVERLAY = os.path.join(HOME, ".config", "team-lead", "healthcheck-extra.json")

# The labels of the three jobs this installer creates are local values. Each
# name here is the key that holds one; main() reads them before it deploys.
JOB_LABEL_KEYS = {
    "healthcheck": "launchd_healthcheck",
    "guard": "launchd_guard",
    "rotate": "launchd_log_rotate",
}
LAUNCH_AGENTS = os.path.join(HOME, "Library", "LaunchAgents")


def plist_path(label):
    return os.path.join(LAUNCH_AGENTS, f"{label}.plist")


def jobs_under_another_label(wanted):
    """Plists in LAUNCH_AGENTS that run one of this installer's programs under
    a label other than the configured one.

    `wanted` maps each deployed program's path to (configured label, the key
    that holds it). Returns (found, unread): `found` is a list of
    (plist path, its label, program, configured label, key), and `unread`
    names the plists that could not be parsed. Such a job keeps running beside
    the one this run would create, so the caller stops instead of installing.
    """
    found, unread = [], []
    try:
        names = sorted(os.listdir(LAUNCH_AGENTS))
    except FileNotFoundError:
        return found, unread
    for name in names:
        if not name.endswith(".plist"):
            continue
        path = os.path.join(LAUNCH_AGENTS, name)
        try:
            with open(path, "rb") as fh:
                plist = plistlib.load(fh)
            args = plist.get("ProgramArguments") or []
            label = plist.get("Label") or name[:-len(".plist")]
        except Exception:
            unread.append(path)
            continue
        for program, (configured, key) in wanted.items():
            if program in args and label != configured:
                found.append((path, label, program, configured, key))
    return found, unread


# Hourly, at :20. It was 3x/day until 2026-09-01, when the log showed the
# cost: the 18:20 run was green, the machine froze around 21:00, and the
# 23:22 run that caught it -- load 13.70/core, both ports down, two tunnels
# unreachable, two sessions dead -- only happened because a human triggered
# it by hand. The next scheduled run at 08:20 would have found everything
# recovered and green, and a multi-hour outage would exist in no record
# anywhere. A green run costs no tokens, so the schedule was the only thing
# buying that blindness.
HOURLY_MINUTE = 20

# The guard is a second, much faster agent -- see the module docstring in
# fleet_guard.py. It exists because HOURS above cannot be tightened: the full
# check does network round-trips and 3x/day is the right cadence for those.
# Machine pressure needs minutes, so it gets its own job with its own budget.
GUARD_INTERVAL = 120

# Log rotation. rotate_fleet_logs.py existed and was proven against a live
# writer, but nothing ran it, so every log was back to growing without bound
# the moment the manual run finished. A policy with no schedule is not a
# policy. Daily, off-hours, keep 3 generations.
ROTATE_DEST = os.path.join(STATE_DIR, "rotate_fleet_logs.py")
ROTATE_HOUR, ROTATE_MINUTE = 4, 10
ROTATE_KEEP = 3

# Every check below asserts an END STATE. Each maps to a specific outage that a
# liveness check called green on -- see the module docstring in the checker.
#
# `{local:<key>}` is replaced with that key of the registry's `local:` block,
# and `{port:<key>}` with the port number of the URL under that key. See
# fill_local() below. A key that is not set stops the install.
BASE_CHECKS = [
    # --- daemons that must be up and owned by launchd (not by a session) ---
    {"type": "launchd", "label": "{local:launchd_notion_receiver}", "skip": "notion bridge retired 2026-09-12"},
    {"type": "launchd", "label": "{local:launchd_github_broker}"},
    # Both spellings, per the fleet rename rule: the job is live under either
    # during the transition and pinning to one produces a false RED.
    {"type": "launchd", "label": ["{local:launchd_board_server}",
                                 "{local:launchd_board_server_former}"]},
    {"type": "launchd", "label": "{local:launchd_board_tunnel}"},
    {"type": "launchd", "label": "{local:launchd_notion_tunnel}", "skip": "notion bridge retired 2026-09-12"},

    # --- the scheduled half: these have no PID between runs, so check_launchd
    #     would be red at every quiet moment. What they owe us is proof they
    #     have ever fired. A job that has never run has never written its
    #     output, so every freshness check on it reads as one ambiguous
    #     missing file -- `runs = 0` is the only signal that separates
    #     "never started" from "wrong path" from "not deployed yet". ---
    {"type": "launchd_ran", "label": "{local:launchd_healthcheck}",
     "why": "this checker itself would report nothing at all"},
    # --- the observation neither agent could make on the day: an FDA grant
    #     lapsed silently and a reboot restored it, so nobody knows whether a
    #     grant survives a restart. This records boot session + readability
    #     every run and compares across the reboot automatically. ---
    {"type": "tcc_grant", "name": "secondary-volume access"},

    {"type": "launchd_ran", "label": "{local:launchd_guard}",
     "why": "nothing would notice a downed loop between hourly checks"},
    {"type": "launchd_ran", "label": "{local:launchd_log_rotate}",
     "why": "the logs would silently go back to growing without bound"},

    # --- exactly one listener per port: two in different address families
    #     both bind successfully and silently steal each other's traffic ---
    {"type": "port", "port": "{port:notion_receiver_url}", "name": "notion receiver", "skip": "notion bridge retired 2026-09-12"},
    {"type": "port", "port": "{port:board_server_url}", "name": "live-feedback"},
    {"type": "port", "port": "{port:github_broker_url}", "name": "github broker"},
    {"type": "port", "port": "{port:hive_url}", "name": "claude-hive"},

    # --- end-to-end paths. The tunnel probe is the only check that proves a
    #     webhook can actually reach the daemon; a local port proves nothing
    #     about what the public hostname routes to. ---
    {"type": "http", "name": "notion tunnel", "skip": "notion bridge retired 2026-09-12", "expect": '"status":"ok"',
     "url": "https://{local:notion_tunnel_host}/health"},
    # An expect marker, because without one this passed on ANY non-empty body
    # -- a wrong service on the port, an error page, or a stale static response
    # all read green.
    {"type": "http", "name": "live-feedback local", "expect": "<title>Workspaces</title>",
     "url": "{local:board_server_url}/"},
    # End-to-end through the cloudflared tunnel, mirroring the notion one. The
    # launchd check on that tunnel only asserts a live PID, so a wedged or
    # misrouted tunnel -- precisely the bug class this checker exists for -- read
    # green forever. The expected JSON body is only producible by the server at
    # the far end of the tunnel, and Cloudflare's own failure pages (1033, 502)
    # are HTML that cannot match. If this check goes red after a routing or
    # access change on the hostname, re-derive the marker.
    {"type": "http", "name": "live-feedback tunnel", "expect": '"error":"not_found"',
     "url": "https://{local:board_tunnel_host}/"},
    # `polling`, not `ok`. The token spec below documents why: /health answers
    # {"ok":true} with no token and no polling at all, so matching on ok made
    # this check pass in precisely the state it existed to catch. Dropping the
    # log-silence bound above is only safe because this one now asserts the
    # broker is actually working.
    {"type": "http", "name": "github broker", "expect": '"polling":true',
     "url": "{local:github_broker_url}/health"},

    # --- the machine itself. Added 2026-08-18 after Bryan reported it feeling
    #     slow: 13GB was swapped out on a 16GB machine and nothing anywhere
    #     said so. Every one of these reads kernel state and names no process,
    #     so it goes red when the machine is short rather than when some
    #     particular program is large. ---
    # Swap ACTIVITY, not level. The old 8.0GB level ceiling sat on the median
    # at the fleet's normal size (1,887 fleet-guard samples, 2026-09-01..03:
    # 8.0GB median at 11 sessions, 10.5GB at 12), and macOS never gives the
    # allocation back, so it ratcheted. Rate of swapout is the thing that
    # actually costs a working day.
    {"type": "swap", "name": "swap", "max_swapout_mb_s": 5.0,
     "sample_seconds": 15},
    {"type": "free_memory", "name": "free memory", "min_free_pct": 15},
    {"type": "load", "name": "load", "max_per_core": 1.5},

    # --- alive and failing: the shape no process check can see ---
    # Email watcher checks RETIRED 2026-09-01. Its Google Cloud project was
    # deleted, so it 401s on every poll -- 72 error lines per 90m, red on every
    # run for days. A check that is red every single run is furniture: it costs
    # attention at each review and carries no information. Restoring it needs
    # Bryan's Google account, so it cannot be fixed from here. Re-add both
    # entries (git history has them) if the GCP project is ever recreated.
    # No silence bound here, deliberately. This receiver logs on Notion events,
    # so its quiet measures Bryan's Notion activity, not the daemon -- 720m
    # fired at 726m on 2026-09-01 while the process was listening and
    # answering /health with 200. A liveness signal you cannot separate from a
    # quiet weekend is not a liveness signal. Responsiveness is asserted by the
    # http check below instead, which a wedged process fails and an idle one
    # passes; the port check alone would not, since a hung process keeps its
    # socket.
    {"type": "log_errors", "name": "notion receiver", "max": 3, "skip": "notion bridge retired 2026-09-12",
     "path": "{local:notion_receiver_log}",
     "pattern": r'"level":\s*"error"', "window_minutes": 90,
     "max_error_streak": 6},
    # An `expect` marker, for the same reason the tunnel check above has one.
    # 2026-09-03: a peer's dev workspaces server bound the receiver's port while the receiver
    # was down, answered this URL, and the check went GREEN -- a port that
    # replies is not the daemon that is supposed to reply. Notion comments were
    # dropped for an unknown stretch behind a green check.
    {"type": "http", "name": "notion receiver", "skip": "notion bridge retired 2026-09-12", "expect": '"status":"ok"',
     "url": "{local:notion_receiver_url}/health"},
    # `ignore` covers the broker start race, and nothing else. Every session's
    # MCP server tries to start a broker if one is not already up; when one is,
    # the attempt fails and logs at error level. It is the expected outcome of
    # a correct design, and it was 70 of the 74 lines keeping this check red --
    # so the genuine token warning arrived as 4 lines in a flood of 74. The
    # honest fix is upstream (do not log an expected condition as an error);
    # until that lands this states the tolerance in one place instead of
    # narrowing the pattern until it catches nothing new.
    {"type": "log_errors", "name": "github broker", "max": 0,
     "path": "{local:github_broker_log}",
     "pattern": r"WARNING|error", "window_minutes": 1440,
     "ignore": r"Failed to start server\. Is port \d+ in use\?",
     # NO max_silence_minutes. THIS LOG IS EVENT-DRIVEN: the broker writes on
     # session register/expire and on watches, and nothing else. A quiet fleet
     # writes nothing, so silence has never distinguished wedged from idle here.
     #
     # It was 360m, then raised to 900m for exactly that reason, and on
     # 2026-09-08 it fired again at 1034m -- a Sunday-into-Monday with no
     # session churn -- while /health returned
     # {"ok":true,"degraded":false,"polling":true,"sessions":9}. Three strikes
     # on a bound that was never measuring the thing it claimed to.
     #
     # Liveness for this daemon comes from the http check plus the token check
     # below, NOT from silence. Note the next spec's warning: /health answers
     # {"ok":true} even with no token and no polling, so bare ok proves nothing.
     # The fields that do are `polling` and `tokenSource`, and on 2026-09-08
     # they read true and "gh auth token" with 9 sessions attached while this
     # check called the broker wedged.
     #
     # A recurring false RED is not free -- it is the one that teaches everyone
     # to skim past the RED list, including the real ones.
     "max_error_streak": 6},

    # --- running but inert: the broker answers {"ok":true} on /health with no
    #     token and simply never polls, so /health is not evidence of anything.
    #     This used to assert the token FILE existed. That stopped being the
    #     question once the broker gained a keyring fallback: the file can be
    #     absent and the broker perfectly healthy. Assert what actually
    #     determines the outcome -- that SOME source answers, in the broker's
    #     own order -- and name which one, since a keyring-backed token and a
    #     file-backed one expire and break differently. ---
    {"type": "token_resolvable", "name": "github token",
     "why": "broker cannot poll without a token from any source",
     "env": "GITHUB_TOKEN",
     "path": "~/.config/github-claude-channel/env",
     "commands": [["/opt/homebrew/bin/gh", "auth", "token"],
                  ["/usr/local/bin/gh", "auth", "token"]],
     "commands_label": "gh keyring"},

    # --- the budget watcher is a tmux loop, not a launchd job, so nothing
    #     restarts it and nothing notices it stopped. Its tmux session can be
    #     alive while the loop inside is dead. The state file's mtime is the
    #     only proof a run completed. Interval is 15m; 45m is three missed
    #     runs, which is a real stall rather than a slow pass. ---
    {"type": "state_fresh", "name": "budget watch",
     "why": "5h-window burn watch is not iterating; a quota wall would go unseen",
     "path": "~/Library/Application Support/team-lead/budget-watch.json",
     "max_age_minutes": 45},

    # --- both tmux monitor loops, read out of the guard's own state. Only the
    #     budget watcher leaves an artifact to age-check; fleet-monitor writes
    #     nothing, so its death was invisible to every other check here. The
    #     guard grades both every 2 minutes, so 15m is seven missed passes. ---
    #     The path is RESOLVED, not spelled out: fleet_guard.py picks its own
    #     state dir the same way this installer picks its deploy root, so a
    #     literal here goes stale the moment the root moves. It did -- the guard
    #     migrated to /opt/fleet and this check spent hours aging an abandoned
    #     file. Only the mtime guard below turned that into a RED; without it
    #     the frozen copy would have reported both loops up forever. ---
    {"type": "monitor_loops", "name": "monitor loops",
     "why": "a downed loop means the fleet is unwatched and nothing says so",
     "path": os.path.join(STATE_DIR, "guard-state.json"),
     "max_age_minutes": 15},

    # --- did anyone actually READ the quota meter? The token-watch is a
    #     session-scoped cron: it dies on every team-lead respawn, and its
    #     re-arm is a SessionStart directive asking the agent to arm it. One
    #     missed read-through and the fleet has no quota instrument, silently
    #     and indefinitely -- exactly what happened 08-30 to 09-01. The budget
    #     watch stayed green throughout because it measures the share split
    #     between projects, not the absolute pool. 8h spans two of the three
    #     daily runs, so a single skipped firing does not cry wolf. ---
    {"type": "rate_limit_hits", "name": "session-limit hits",
     "why": "six episodes in four days were each found by Bryan, not by us",
     "window_hours": 24},
    {"type": "trend_log", "name": "quota trend log",
     "why": "a dead token-watch reads exactly like a fleet that is fine",
     "path": os.path.join(REPO, "docs/process/token-control.md"),
     # 8h. Bryan re-armed the token-watch to every 3h on 2026-09-19, and the
     # schedule on its board row is the only authority for the cadence -- read
     # it rather than trusting this number. Under the 7 daily fires he set, the
     # largest structural gap is the 00:00 -> 06:00 one, so 8h leaves a run's
     # worth of headroom and still catches two consecutive misses.
     #
     # 8h was previously REJECTED here, and a reader who remembers that needs
     # the reason it is now correct: under the old 8:07/13:07/18:07 cadence the
     # overnight gap was ~14h, so 8h went RED every morning on a healthy meter
     # and the bound was widened to 16. The midnight run is what removed that
     # gap. 16h under the new cadence stays green through two and a half missed
     # runs, which is the failure this check exists to catch.
     "max_age_hours": 8},

    # --- the monitor auditing itself. Editing the repo copy changes nothing;
    #     launchd execs the deployed copy. Without this, a forgotten redeploy
    #     means every check below silently runs the OLD file, three green times
    #     a day, with no surface saying the new one never ran. ---
    {"type": "self_version", "name": "checker version",
     "source": os.path.join(REPO_ROOT, "scripts", "fleet_healthcheck.py")},

    # --- delivery, not schedule: the archiver's launchd job died 2026-08-08 and
    #     nothing surfaced it for 17 days, because running the analysis pipeline
    #     by hand copied the same files and kept the folder looking current. This
    #     asserts transcripts ARRIVED, so it fails whichever path stops. Age is
    #     the signal, not count -- a fresh pipeline run drives count to ~0 by
    #     construction, while age is monotonic until something actually copies. ---
    {"type": "archive_backlog", "name": "transcript archive",
     "live_root": "~/.claude/projects",
     "archive_root": "~/dev/weekly-review-transcripts",
     "max_age_days": 21,
     "owner": "Weekly Review (owns the pipeline + archive-transcripts.sh)"},

    # --- the wake half. A plugin enabled without a launch flag has the tools
    #     and receives no events; argv is the only place that shows. ---
    {"type": "channel_flags", "name": "channel flags", "required": [
        "server:claude-hive",
        ["plugin:claude-workspaces@claude-workspaces",
         "plugin:live-feedback@claude-live-feedback"],
        "plugin:notion-channel-mcp@notion-channel-mcp",
        "plugin:github-claude-channel@github-claude-channel",
    ]},
]


LOCAL_TOKEN = re.compile(r"\{(local|port):([a-z][a-z0-9_]*)\}")


def fill_local(obj, values, missing=None):
    """`obj` with every `{local:<key>}` and `{port:<key>}` token replaced.

    Raises local_config.LocalConfigError naming every key that is not set, or
    whose URL carries no port. A token is never left in place and never
    replaced with a default: a check on a made-up address reads green or red
    for reasons that have nothing to do with the service.
    """
    top = missing is None
    if top:
        missing = []

    def value(kind, key):
        raw = values.get(key)
        if not raw:
            missing.append(key)
            return None
        if kind == "local":
            return raw.rstrip("/") if key.endswith("_url") else raw
        try:
            port = urllib.parse.urlparse(raw).port
        except ValueError:
            port = None
        if port is None:
            missing.append(f"{key} (no port in its URL)")
        return port

    if isinstance(obj, dict):
        # A check marked `skip` never runs, so a key only it uses is not
        # needed: its token is filled with nothing and nobody reads it.
        sink = [] if obj.get("skip") else missing
        out = {k: fill_local(v, values, sink) for k, v in obj.items()}
    elif isinstance(obj, list):
        out = [fill_local(v, values, missing) for v in obj]
    elif isinstance(obj, str):
        whole = LOCAL_TOKEN.fullmatch(obj)
        if whole:
            out = value(whole.group(1), whole.group(2))
        else:
            out = LOCAL_TOKEN.sub(
                lambda m: str(value(m.group(1), m.group(2)) or ""), obj)
    else:
        out = obj
    if top and missing:
        raise local_config.LocalConfigError(
            "COULD NOT READ local values: the `local:` block of "
            f"{REGISTRY} does not set {', '.join(sorted(set(missing)))}. "
            "registry.yaml.example shows each key.")
    return out


def registry_sessions():
    """One session check per `always_up: true` project, keyed on its real path.

    Deliberately NOT `respawn: true`. That flag means "bring this back on a
    fleet restart", not "must be running now" -- the fleet is lean by default
    and most peers are correctly down between tasks. Keying on it made the very
    first run report five intended-idle projects as failures, which is how a
    monitor teaches you to ignore it.

    Minimal regex parse, same approach as respawn.py -- no PyYAML dependency.
    """
    if not os.path.exists(REGISTRY):
        print(f"  ! no registry at {REGISTRY}; skipping session checks")
        return []

    with open(REGISTRY) as f:
        lines = f.read().splitlines()

    out, key, path, name, always_up = [], None, None, None, False

    def flush():
        if key and always_up and path:
            real = os.path.realpath(os.path.expanduser(path))
            # max_idle_hours is long on purpose: idle is the correct state
            # for a peer between tasks, so a tight bound would go red on a
            # session working exactly as intended. This catches "alive and
            # processing nothing at all", not "quiet this hour".
            out.append({"type": "session", "cwd": real,
                        "name": f"session: {name or key}",
                        "max_idle_hours": 36})

    for line in lines:
        m = re.match(r"^  ([A-Za-z0-9_.-]+):\s*$", line)
        if m:
            flush()
            key, path, name, always_up = m.group(1), None, None, False
            continue
        m = re.match(r"^    path:\s*(.+?)\s*$", line)
        if m:
            path = m.group(1).strip('"\'')
        m = re.match(r"^    always_up:\s*true\b", line)
        if m:
            always_up = True
        m = re.match(r"^    session_name:\s*(.+?)\s*$", line)
        if m:
            name = m.group(1).split("#")[0].strip().strip('"\'')
    flush()
    return out


def registry_stable_ids():
    """The stable id each registered project's sessions register under.

    sha256 of the PHYSICAL path, truncated to 12 hex -- the same derivation the
    hive uses. The symlinked spelling is deliberately excluded: a row filed under
    it is exactly the undeliverable case the subscription check exists to catch.
    """
    if not os.path.exists(REGISTRY):
        return []
    ids = set()
    with open(REGISTRY) as f:
        for line in f:
            m = re.match(r"^    path:\s*(.+?)\s*$", line)
            if m:
                real = os.path.realpath(os.path.expanduser(m.group(1).strip('"\'')))
                ids.add(hashlib.sha256(real.encode()).hexdigest()[:12])
    return sorted(ids)


def plugin_version_checks():
    """One staleness check per directory-source plugin.

    Generated here rather than hand-listed because this runs interactively and
    can actually read the plugin repos; the checker itself runs under launchd
    and cannot open anything on the secondary volume (it delegates those reads
    to bun at runtime).

    Only directory-source marketplaces are checked — those are the ones whose
    source tree is a local repo that can silently get ahead of the installed
    cache. A remote marketplace has no local source to drift from.
    """
    known = os.path.join(HOME, ".claude", "plugins", "known_marketplaces.json")
    if not os.path.exists(known):
        print("  ! no known_marketplaces.json; skipping plugin checks")
        return []

    with open(known) as f:
        data = json.load(f)
    markets = data.get("marketplaces", data)

    out = []
    for mkt, meta in (markets.items() if isinstance(markets, dict) else []):
        src = (meta or {}).get("source") or {}
        if src.get("source") != "directory":
            continue
        root = os.path.realpath(os.path.expanduser(src.get("path", "")))
        cache_root = os.path.join(HOME, ".claude", "plugins", "cache", mkt)
        if not os.path.isdir(root) or not os.path.isdir(cache_root):
            continue
        for plugin in sorted(os.listdir(cache_root)):
            if not os.path.isdir(os.path.join(cache_root, plugin)):
                continue
            manifest = find_manifest(root, plugin)
            if not manifest:
                print(f"  ! {plugin}: no plugin.json found under {root}")
                continue
            out.append({
                "type": "plugin_version", "name": f"plugin: {plugin}",
                "plugin": plugin, "marketplace": mkt,
                "cache_dir": os.path.join(cache_root, plugin),
                "source_manifest": manifest,
            })
    return out


def find_manifest(root, plugin):
    """Locate `<...>/.claude-plugin/plugin.json` whose name matches `plugin`.

    Skips git worktrees and takes the SHALLOWEST match. Both matter: the
    live-feedback repo keeps worktrees under `.claude/worktrees/`, each with a
    full copy of the plugin pinned at whatever version that branch forked from.
    A plain walk hit a worktree copy at 0.0.2 first and reported the plugin as
    current while the fleet ran four versions behind — a staleness check that
    is silently always-green, which is worse than not having one.
    """
    candidates = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in (".git", "node_modules", "__pycache__",
                                    "worktrees", ".claude-worktrees")]
        if os.path.basename(dirpath) != ".claude-plugin":
            continue
        if "plugin.json" not in filenames:
            continue
        candidates.append(os.path.join(dirpath, "plugin.json"))

    # Shallowest first, so the main tree beats any nested copy.
    candidates.sort(key=lambda p: (p.count(os.sep), p))
    for path in candidates:
        try:
            with open(path) as f:
                if json.load(f).get("name") == plugin:
                    return path
        except Exception:
            continue
    return candidates[0] if candidates else None


def check_ident(c):
    """What an overlay entry is matched on: label, then name, then type and
    port. A label may be a list of spellings, which is joined so the result
    can key a dict."""
    label = c.get("label")
    if isinstance(label, (list, tuple)):
        label = ",".join(str(x) for x in label)
    return label or c.get("name") or f"{c.get('type')}:{c.get('port')}"


def main():
    # The checkout's path goes into the deploy root and the guard restarts the
    # monitor loops from it. Run from a linked worktree it would be that
    # worktree's path, which is removed when its branch is done.
    if linked_worktree(REPO):
        print(f"NOT DEPLOYED. {REPO} is a linked git worktree. Run this from "
              f"the main checkout: the deployed jobs are pointed at the "
              f"checkout the installer runs in.", file=sys.stderr)
        return 2
    # Read the local values BEFORE anything is deployed. A run that cannot read
    # them stops here and says so: a config written without them would check
    # nothing real, and the deployed guard would have no hive address.
    try:
        values = local_config.load(REGISTRY)
        base_checks = fill_local(BASE_CHECKS, values)
        deployed_values = fill_local(
            {k: "{local:%s}" % k for k in DEPLOYED_LOCAL_KEYS}, values)
        labels = fill_local(
            {job: "{local:%s}" % k for job, k in JOB_LABEL_KEYS.items()}, values)
    except local_config.LocalConfigError as e:
        print(f"NOT DEPLOYED. {e}", file=sys.stderr)
        return 2
    # One label for two of the jobs would install one job and report three.
    by_label = {}
    for job, label in labels.items():
        by_label.setdefault(label, []).append(JOB_LABEL_KEYS[job])
    shared = {label: keys for label, keys in by_label.items() if len(keys) > 1}
    if shared:
        for label, keys in shared.items():
            print(f"NOT DEPLOYED. {' and '.join(f'`{k}`' for k in keys)} in the "
                  f"`local:` block of {REGISTRY} are both `{label}`. Each of "
                  f"the jobs the installer creates needs its own label. "
                  f"Nothing was changed.", file=sys.stderr)
        return 2
    print(f"read local values from the `local:` block of {REGISTRY}")
    deployed_values[local_config.REPO_ROOT_KEY] = REPO_ROOT
    LABEL, GUARD_LABEL, ROTATE_LABEL = (
        labels["healthcheck"], labels["guard"], labels["rotate"])
    PLIST, GUARD_PLIST, ROTATE_PLIST = (
        plist_path(LABEL), plist_path(GUARD_LABEL), plist_path(ROTATE_LABEL))

    if "--no-agent" not in sys.argv:
        # Before anything is written. A job that already runs one of these
        # programs under another label would keep running beside the new one.
        found, unread = jobs_under_another_label({
            DEST: (LABEL, JOB_LABEL_KEYS["healthcheck"]),
            GUARD_DEST: (GUARD_LABEL, JOB_LABEL_KEYS["guard"]),
            ROTATE_DEST: (ROTATE_LABEL, JOB_LABEL_KEYS["rotate"]),
        })
        for path in unread:
            print(f"  ! could not read {path}; not checked for a job under "
                  f"another label")
        if found:
            print("NOT DEPLOYED. A launchd job already runs a program this "
                  "installer deploys, under a label the local block does not "
                  "name:", file=sys.stderr)
            for path, label, program, configured, key in found:
                print(f"  {path} runs {program} as `{label}`, and `{key}` in "
                      f"the `local:` block of {REGISTRY} is `{configured}`.",
                      file=sys.stderr)
            print("Either set the key to the label the job has, or remove "
                  "that job yourself (`launchctl bootout gui/$(id -u)/<label>` "
                  "and delete its plist), then rerun. Nothing was changed.",
                  file=sys.stderr)
            return 2

    os.makedirs(STATE_DIR, exist_ok=True)

    # The values and their reader go first, and the values file is replaced in
    # one step: the guard runs every few minutes and imports both, so it must
    # never find the new guard beside a missing reader or a half-written file.
    tmp_values = LOCAL_VALUES_DEST + ".tmp"
    fd = os.open(tmp_values, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(deployed_values, f, indent=2)
    os.replace(tmp_values, LOCAL_VALUES_DEST)
    shutil.copy2(LOCAL_CONFIG_SRC, LOCAL_CONFIG_DEST)
    shutil.copy2(SRC, DEST)
    shutil.copy2(GUARD_SRC, GUARD_DEST)
    shutil.copy2(ROTATE_SRC, ROTATE_DEST)
    os.chmod(DEST, 0o755)
    print(f"deployed checker -> {DEST}")
    print(f"deployed local values ({', '.join(deployed_values)}) -> {LOCAL_VALUES_DEST}")

    # Leave no second copy behind after a root change -- a stale config in the
    # old root is a monitor reporting on a config nobody maintains any more.
    if STATE_DIR != FALLBACK_ROOT:
        for stale in ("fleet_healthcheck.py", "healthcheck-config.json",
                      "healthcheck-status.json"):
            p = os.path.join(FALLBACK_ROOT, stale)
            if os.path.exists(p):
                os.remove(p)
                print(f"  removed stale {p}")

    checks = list(base_checks)
    sessions = registry_sessions()
    plugins = plugin_version_checks()
    checks.extend(sessions)
    checks.extend(plugins)
    known = registry_stable_ids()
    checks.append({"type": "subscription_targets", "name": "sentry subscriptions",
                   "db": "~/.sentry-channel.db", "table": "subscriptions",
                   "column": "peer_stable_id", "label_column": "project_slug",
                   "known_ids": known,
                   "hive_url": deployed_values["hive_url"]})
    print(f"  {len(BASE_CHECKS)} infra + {len(sessions)} session "
          f"+ {len(plugins)} plugin checks")

    # An overlay entry replaces a base entry with the same name/label, so a
    # daemon can be silenced or retuned locally without editing this file.
    if os.path.exists(OVERLAY):
        with open(OVERLAY) as f:
            extra = json.load(f).get("checks", [])
        by_id = {check_ident(c): c for c in checks}
        for c in extra:
            by_id[check_ident(c)] = c
        checks = list(by_id.values())
        print(f"  merged {len(extra)} overlay checks from {OVERLAY}")

    with open(CONFIG, "w") as f:
        json.dump({"checks": checks}, f, indent=2)
    print(f"wrote config -> {CONFIG} ({len(checks)} checks)")

    if "--no-agent" in sys.argv:
        return 0

    plist = {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", DEST],
        # Minute with no Hour means every hour, at that minute.
        "StartCalendarInterval": [{"Minute": HOURLY_MINUTE}],
        "RunAtLoad": True,
        "StandardOutPath": os.path.join(HOME, "Library/Logs/fleet-healthcheck.log"),
        "StandardErrorPath": os.path.join(HOME, "Library/Logs/fleet-healthcheck.log"),
        "EnvironmentVariables": {
            "HOME": HOME,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    with open(PLIST, "wb") as f:
        plistlib.dump(plist, f)

    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", PLIST],
                       capture_output=True, text=True)
    if r.returncode:
        print(f"bootstrap FAILED: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"scheduled {LABEL} hourly at :{HOURLY_MINUTE:02d} local")

    guard_plist = {
        "Label": GUARD_LABEL,
        "ProgramArguments": ["/usr/bin/python3", GUARD_DEST],
        "StartInterval": GUARD_INTERVAL,
        "RunAtLoad": True,
        "StandardOutPath": os.path.join(HOME, "Library/Logs/fleet-guard.log"),
        "StandardErrorPath": os.path.join(HOME, "Library/Logs/fleet-guard.log"),
        "EnvironmentVariables": {
            "HOME": HOME,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    with open(GUARD_PLIST, "wb") as f:
        plistlib.dump(guard_plist, f)
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{GUARD_LABEL}"],
                   capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", GUARD_PLIST],
                       capture_output=True, text=True)
    if r.returncode:
        print(f"guard bootstrap FAILED: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"scheduled {GUARD_LABEL} every {GUARD_INTERVAL}s")

    rotate_plist = {
        "Label": ROTATE_LABEL,
        "ProgramArguments": ["/usr/bin/python3", ROTATE_DEST, "--apply",
                             "--keep", str(ROTATE_KEEP)],
        "StartCalendarInterval": [{"Hour": ROTATE_HOUR, "Minute": ROTATE_MINUTE}],
        "StandardOutPath": os.path.join(HOME, "Library/Logs/fleet-log-rotate.log"),
        "StandardErrorPath": os.path.join(HOME, "Library/Logs/fleet-log-rotate.log"),
        "EnvironmentVariables": {
            "HOME": HOME,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    with open(ROTATE_PLIST, "wb") as f:
        plistlib.dump(rotate_plist, f)
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{ROTATE_LABEL}"],
                   capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", ROTATE_PLIST],
                       capture_output=True, text=True)
    if r.returncode:
        print(f"rotate bootstrap FAILED: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"scheduled {ROTATE_LABEL} daily at "
          f"{ROTATE_HOUR:02d}:{ROTATE_MINUTE:02d}, keep {ROTATE_KEEP}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
