#!/usr/bin/env python3
"""Minutes-scale machine-pressure guard. Runs under launchd; costs no tokens.

Why this exists separately from fleet_healthcheck.py
----------------------------------------------------
The healthcheck already carries swap / free-memory / load checks (added
2026-08-18) -- coverage was never the gap. It runs three times a day, and on
2026-08-31 the machine went from healthy to a hard freeze in about two hours
between two scheduled runs. Every one of those three checks would have been RED
and not one of them executed. An instrument sampled slower than the failure it
watches cannot see the failure.

So: same metrics, 2-minute cadence, and an EARLIER threshold than the
healthcheck's. A warning at 95% swap is useless -- by then the machine is
already unresponsive and the notification will not paint.

Boot-disk discipline
--------------------
Everything here reads sysctl, ps, or the tmux socket in /private/tmp. Nothing
touches /Volumes/Data, because a launchd-invoked Apple-signed binary is denied
every operation on that volume (see docs/process/fleet-ops.md). That constraint
is the reason this file is deliberately dumb: no transcripts, no registry, no
repo. The moment it needs any of those it stops working under launchd and starts
lying about it.

Notify on the CROSSING, not on the state
----------------------------------------
Firing every two minutes while a condition persists trains you to ignore it,
which is how the email watcher became furniture. This notifies when a cause
appears or reaches a band it was not reported at in the last 30 minutes
(ALERT_CAP_SEC), once when the machine recovers, and otherwise at most every
2 hours (RENOTIFY_UNCHANGED_SEC).

A reading that wobbles around a threshold is not a crossing
----------------------------------------------------------
Each alert wakes an agent session that pays its whole context to read it. Three
things keep a wobble from resending (see settle_bands and decide_alert):
  - a band is left only after DEESCALATE_RUNS runs clear of its threshold by
    HYSTERESIS, or LONG_BELOW_RUNS runs under the threshold itself;
  - every cause an alert named is remembered for ALERT_CAP_SEC, so the same
    cause at the same band is not news again inside that window;
  - recovery is announced only after the calm has held and ALERT_CAP_SEC has
    passed since the last alert, so a dip between two peaks is not a recovery.
The alert text names the bands as they read on this run, not the held ones.

A reading that cannot be read is a cause of its own: after DEESCALATE_RUNS
runs unread it is sent as "<reading> unreadable", resent every 2 hours while
it stands, and is never a recovery. A rate or trend that is only waiting for
its first samples (after a sleep, a reboot, a rotated history) is not that.
"""

import getpass
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

HOME = os.path.expanduser("~")
PREFERRED_ROOT = "/opt/fleet"
FALLBACK_ROOT = os.path.join(HOME, "Library", "Application Support", "team-lead")
STATE_DIR = PREFERRED_ROOT if os.path.isdir(PREFERRED_ROOT) else FALLBACK_ROOT
STATE = os.path.join(STATE_DIR, "guard-state.json")
HEALTHCHECK_STATUS = os.path.join(STATE_DIR, "healthcheck-status.json")
HISTORY = os.path.join(STATE_DIR, "guard-history.jsonl")

# The healthcheck runs hourly. If its status file is older than this, a
# scheduled cycle was missed -- which is exactly what happens when the
# machine is too wedged to run it.
HEALTHCHECK_STALE_MIN = (100, 240)

# Bands are (warn, critical). Warn sits below the healthcheck's RED line on
# purpose -- this instrument's job is lead time, not agreement.
SWAP_GB = (6.0, 12.0)          # healthcheck goes RED at 8.0
FREE_PCT = (25, 12)            # healthcheck goes RED under 15
LOAD_PER_CORE = (1.2, 3.0)     # healthcheck goes RED over 1.5
ORPHAN_WORKERS = (4, 10)       # PPID-1 test workers: a leak, not a run
BOOT_FREE_GB = (25.0, 20.0)    # swapfiles live on the boot disk; critical under 20 set by the owner 2026-09-30
ANON_GB = (10.0, 13.0)         # anonymous+compressed demand on a 16GB machine

# Why anonymous pages and free boot disk are here, and RSS is not enough
# --------------------------------------------------------------------
# On 2026-09-09 the machine went from swap 0GB to 41GB in fourteen minutes and
# had to be power-cycled. Nothing in this file could say what took the memory,
# and the one number that looked like it should have -- `claude_gb`, the summed
# RSS of the claude sessions -- FELL from 3.6GB to 1.55GB while it happened.
# That is not noise. RSS counts resident pages, so it drops as the crisis
# deepens and the pages move to swap: the metric is anti-correlated with the
# thing it appears to measure, and reading it as "the sessions were small"
# is the trap.
#
# `Anonymous pages` + the compressor is the population that CAN go to swap, so
# it keeps rising while RSS falls. Free boot-disk space matters because the
# swapfiles are written there: 41GB of swap on a volume with tens of GB free is
# a second wall behind the first one, and nothing was watching it either.


# Trend and paging bands (added 2026-10-23).
#
# On 2026-10-22 swap climbed from ~14GB to 16GB over three hours while load per
# core read 0.4-0.7 in every snapshot, so each alert read "high swap, low load,
# wait". Then the machine stalled (1-min load 25 on 10 cores) with Chrome
# renderers holding ~11GB. A point-in-time number cannot say "rising"; the
# direction needs the history, and active paging needs a rate. Load per core is
# the wrong instrument for a machine that is waiting on the disk.
SWAP_TREND_GB = (1.5, 4.0)            # rise over the window; (warn, critical)
SWAP_TREND_WINDOW_SEC = 2 * 60 * 60
SWAP_TREND_MIN_SPAN_SEC = 40 * 60     # less history than this: say so, not "flat"
PAGING_MB_S = (50.0, 150.0)           # pageouts + the two-way part of pageins
PAGEIN_ONLY_MB_S = (100.0, 150.0)     # pageins, counted only as far as pageouts back them
PAGEIN_PER_PAGEOUT = 20.0             # pageins count up to this many times the pageout rate
PAGEIN_SUSTAINED_MB_S = 100.0         # pageins alone: warn at or above this rate...
PAGEIN_SUSTAINED_RUNS = 3             # ...on this many runs in a row...
PAGEIN_SWAP_GB = 8.0                  # ...while swap is at or above this (half of RAM)
PAGEIN_RUN_GAP_SEC = 5 * 60           # runs further apart than this are not "in a row"
PAGING_MAX_GAP_SEC = 15 * 60          # older previous sample: no rate, say so
RENOTIFY_UNCHANGED_SEC = 2 * 60 * 60  # an unchanged alert is resent this rarely
ALERT_CAP_SEC = 30 * 60               # a cause already reported is not news for this long
HYSTERESIS = 0.15                     # a band is left once clear of its threshold by this share
DEESCALATE_RUNS = 3                   # ...for this many runs in a row,
LONG_BELOW_RUNS = 15                  # or under the threshold itself for this many (~30 min)
STATE_FRESH_SEC = 15 * 60             # an older previous run holds no band (sleep, reboot)

RANK = {"ok": 0, "unknown": 0, "warn": 1, "critical": 2}
BAD = ("warn", "critical")
UNREADABLE = "unreadable: "           # prefix of the cause for a reading that reads unknown

# A renderer that has burned this much CPU at this average load is a runaway
# tab, not a busy one. Any user: a renderer in another account still costs the
# shared RAM and CPU.
RUNAWAY_CPU_SEC = 10 * 60 * 60
RUNAWAY_CPU_FRACTION = 0.5
CHROME_FIX = ("Chrome Memory Saver (chrome://settings/performance) or close "
              "tabs; the guard does not kill it")

# tmux loops that must be alive, and the script each one runs.
#
# These paths are on /Volumes/Data, which this process cannot read -- and does
# not need to. It hands the path to tmux; the tmux SERVER forks the child, so
# the loop inherits the server's disk access rather than launchd's. That is the
# whole trick, and it is why revival works from here at all.
#
# It does NOT follow that a server has to already exist. Access attaches to the
# tmux binary, not to a running server, so a server launchd starts itself reads
# the volume exactly as well as one started from a Terminal -- measured with a
# fresh socket under `launchctl submit`, which is the cold-boot case. The guard
# therefore revives from no-server too, and `--selftest --cold` is what proves
# it on this machine rather than by argument.
#
# The checkout's path is not written in this file. A deployed copy cannot work
# it out, so install_healthcheck.py writes it beside this script and
# local_config.py reads it; in a checkout it is the folder above this script.
# When it cannot be read a loop's command is None: the loop is still checked,
# and revive() says why it was not restarted.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
try:
    import local_config
    _try_read = local_config.try_read
except ImportError as _e:       # the reader itself is a "could not read" too
    local_config = None

    def _try_read(read, _why=("COULD NOT READ local values: local_config.py "
                              f"is not beside this script ({_e}). Rerun "
                              "scripts/install_healthcheck.py from the main "
                              "checkout.")):
        return None, _why

REPO_ROOT, REPO_ROOT_ERROR = _try_read(lambda: local_config.repo_root())
# Where sessions keep scratch files. Unreadable only narrows what the orphan
# reaper may kill, so it is not an alert.
SESSION_TMP_DIR, _ = _try_read(lambda: local_config.get("session_tmp_dir"))
# The folder that holds the checkout. --probe and --selftest list it to see
# whether the volume it is on can be read from the context they run in.
CHECKOUTS_DIR = os.path.dirname(REPO_ROOT) if REPO_ROOT else None
REPO_ROOT_FIX = ("Rerun scripts/install_healthcheck.py from the main checkout; "
                 "it writes the path beside this script.")
# What revive() says when it had no command to run, and what a banner shows of
# a message: notify() cuts there.
NO_PATH = "the checkout's path could not be read"
NOTIFY_MAX = 240
LOOP_SCRIPTS = {
    "fleet-budget": "fleet_budget_loop.sh",
    "fleet-monitor": "fleet_monitor_loop.sh",
}


def _loop_command(path):
    """The tmux command for a loop script, safe for a path with a space in it.

    revive() puts the command in a shell line, and tmux hands a command that
    arrives as one argument to a shell of its own. The path is therefore read
    by two shells and is quoted once for each. A path with nothing to quote
    comes out as written.
    """
    return shlex.quote(shlex.quote(path))


LOOPS = {name: (_loop_command(f"{REPO_ROOT}/scripts/{script}")
                if REPO_ROOT else None)
         for name, script in LOOP_SCRIPTS.items()}
# The hive broker is checked by its /health route, not by a tmux session: it
# may be running outside tmux (started by the first hive client), and that copy
# holds the port. It is revived into a tmux session only when /health fails.
# It died silently on 2026-11-06; every hive alert, this guard's included,
# then failed with "Unable to connect" until it was restarted by hand.
HIVE_BROKER = "hive-broker"


def _hive_url():
    """(base URL of the hive broker, "") from this machine's local values, or
    (None, why) when they cannot be read.

    The address is not written in this file. install_healthcheck.py copies it
    into the deploy root beside this script, and local_config.py reads it from
    there (or from the registry when this runs from a checkout). There is no
    built-in address to fall back to: a guessed port that answers is some
    other service, and that reads as a healthy broker.
    """
    return _try_read(lambda: local_config.get("hive_url").rstrip("/"))


HIVE_URL, HIVE_URL_ERROR = _hive_url()
HIVE_HEALTH = f"{HIVE_URL}/health" if HIVE_URL else None
# bun's own installer and the hive's setup steps both install under the home
# folder, so the broker's command is built from it. It reaches tmux as two
# arguments, which tmux runs without a shell, so each is quoted once.
LOOPS[HIVE_BROKER] = (f"{shlex.quote(f'{HOME}/.bun/bin/bun')} "
                      f"{shlex.quote(f'{HOME}/claude-hive-mcp/broker.ts')}")
TMUX = "/opt/homebrew/bin/tmux"
# Socket override, used only by `--selftest --cold`. A named socket that no
# server is listening on forces tmux to START one, which is the cold-boot
# condition; the default socket almost always has a server already and would
# quietly test the easy case instead.
TMUX_SOCKET = ""


def tmux():
    return f"{TMUX} {TMUX_SOCKET}".rstrip()


def sh(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout)
        return r.stdout.strip(), r.returncode
    except Exception as e:
        return f"EXC:{e}", 1


def sysctl(name):
    out, rc = sh(f"/usr/sbin/sysctl -n {name}")
    return out if rc == 0 else None


def _raw_band(value, warn, crit, higher_is_worse):
    if higher_is_worse:
        if value >= crit:
            return "critical"
        if value >= warn:
            return "warn"
    else:
        if value <= crit:
            return "critical"
        if value <= warn:
            return "warn"
    return "ok"


def band(value, warn, crit, higher_is_worse=True, prev=None):
    """The band for `value`. `prev` is the band this reading had on the last
    run: entering a band uses the threshold as written, leaving one needs the
    value to clear the threshold by HYSTERESIS. Without `prev` there is no
    margin. An unreadable value is "unknown" whatever `prev` was."""
    if value is None:
        return "unknown"
    raw = _raw_band(value, warn, crit, higher_is_worse)
    if prev not in BAD or RANK[raw] >= RANK[prev]:
        return raw
    k = (1 - HYSTERESIS) if higher_is_worse else (1 + HYSTERESIS)
    held = _raw_band(value, warn * k, crit * k, higher_is_worse)
    return held if RANK[held] <= RANK[prev] else prev


def read_metrics():
    m = {}

    raw = sysctl("vm.swapusage")
    hit = re.search(r"used\s*=\s*([\d.]+)M", raw or "")
    m["swap_gb"] = round(float(hit.group(1)) / 1024, 2) if hit else None

    lvl = sysctl("kern.memorystatus_level")
    m["free_pct"] = int(lvl) if lvl and lvl.isdigit() else None

    raw = sysctl("vm.loadavg")
    hit = re.search(r"([\d.]+)", raw or "")
    ncpu = sysctl("hw.ncpu")
    if hit and ncpu and ncpu.isdigit():
        m["ncpu"] = int(ncpu)
        m["load_per_core"] = round(float(hit.group(1)) / int(ncpu), 2)
    else:
        m["ncpu"], m["load_per_core"] = None, None

    # Orphaned test workers. PPID 1 means the parent runner is gone and launchd
    # adopted them -- that is a permanent leak, not a test run in progress. This
    # was half the cause of the 2026-08-31 freeze (19 workers, 14 minutes old).
    out, _ = sh("/bin/ps -axo ppid=,rss=,args= | /usr/bin/grep -E "
                "'vitest|jest' | /usr/bin/grep -v grep")
    orphans, orphan_rss = 0, 0
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            ppid, rss = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if ppid == 1:
            orphans += 1
            orphan_rss += rss
    m["orphan_workers"] = orphans
    m["orphan_worker_gb"] = round(orphan_rss / 1024 / 1024, 2)

    out, _ = sh("/bin/ps -axo rss=,args= | /usr/bin/grep -E '/bin/claude' "
                "| /usr/bin/grep -v grep")
    rss_total, sessions = 0, 0
    for line in out.splitlines():
        parts = line.split(None, 1)
        try:
            rss_total += int(parts[0])
            sessions += 1
        except (ValueError, IndexError):
            continue
    m["claude_sessions"] = sessions
    m["claude_gb"] = round(rss_total / 1024 / 1024, 2)

    # Anonymous + compressed pages: the population that can be swapped, and the
    # one number that keeps RISING through a swap event while every RSS falls.
    raw = sysctl("vm.pagesize") or ""
    hit = re.search(r"(\d+)", raw)
    pagesize = int(hit.group(1)) if hit else 16384
    out, _ = sh("/usr/bin/vm_stat")
    pages = {}
    for line in out.splitlines():
        hit = re.match(r'"?([^":]+)"?:\s+(\d+)', line.strip())
        if hit:
            pages[hit.group(1).strip().lower()] = int(hit.group(2))
    anon = pages.get("anonymous pages", 0)
    comp = pages.get("pages occupied by compressor", 0)
    m["anon_gb"] = round(anon * pagesize / 1024 ** 3, 2) if anon else None
    m["compressed_gb"] = round(comp * pagesize / 1024 ** 3, 2) if comp else None

    # Cumulative paging counters: only a DIFFERENCE between two runs means
    # anything, so keep the raw counters and the clock they were read at.
    m["pagesize"] = pagesize
    m["pageins"] = pages.get("pageins")
    m["pageouts"] = pages.get("pageouts")
    m["epoch"] = time.time()

    # Free space on the BOOT disk, which is where the swapfiles are written.
    try:
        st = os.statvfs(STATE_DIR)
        m["boot_free_gb"] = round(st.f_bavail * st.f_frsize / 1024 ** 3, 2)
    except OSError:
        m["boot_free_gb"] = None

    # Age of the hourly healthcheck's last completed run.
    #
    # A job that does not run cannot report that it did not run. That is not a
    # gap in the healthcheck, it is a property of self-reporting, and the only
    # cure is a second job on a different schedule asserting the first one's
    # freshness. This guard is that second job. The 2026-08-31 freeze is the
    # case: the machine was too wedged to run anything, and every instrument
    # that could have said so was one of the things not running.
    try:
        age = (time.time() - os.path.getmtime(HEALTHCHECK_STATUS)) / 60
        m["healthcheck_age_min"] = round(age, 1)
    except OSError:
        m["healthcheck_age_min"] = None

    return m


def parse_cpu_time(raw):
    """ps `time`, `[[dd-]hh:]mm:ss[.cc]`, to seconds. None if it does not parse."""
    m = re.match(r"^(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)(?:\.(\d+))?$",
                 (raw or "").strip())
    if not m:
        return None
    dd, hh, mm, ss, frac = m.groups()
    secs = ((int(dd or 0) * 24 + int(hh or 0)) * 60 + int(mm)) * 60 + int(ss)
    return secs + (float("0." + frac) if frac else 0.0)


def parse_process_table(raw):
    """Rows from `ps -axo pid=,user=,rss=,time=,etime=,comm=`.

    `comm` is last because macOS gives the full executable path and it holds
    spaces ("Google Chrome Helper (Renderer)"). Unparseable lines are skipped.
    """
    rows = []
    for line in (raw or "").splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        try:
            pid, rss = int(parts[0]), int(parts[2])
        except ValueError:
            continue
        rows.append({"pid": pid, "user": parts[1], "rss_kb": rss,
                     "cpu_sec": parse_cpu_time(parts[3]),
                     "wall_sec": parse_ps_etime(parts[4]),
                     "comm": parts[5].strip()})
    return rows


def read_process_table():
    """The parsed table, or None if `ps` could not be read (never [] for that)."""
    out, rc = sh("/bin/ps -axo pid=,user=,rss=,time=,etime=,comm=", timeout=15)
    if rc != 0:
        return None
    return parse_process_table(out)


def is_chrome(comm):
    return "google chrome" in comm.lower()


def is_chrome_renderer(comm):
    # Seen live: "Google Chrome Helper (Renderer)" and, in another build,
    # "Google Chrome Helper (Aperitif Renderer)".
    low = comm.lower()
    return "google chrome helper" in low and "renderer" in low


def phys_footprint_mb(pid):
    """Real memory for one pid, compressed pages included. None if unreadable."""
    out, rc = sh(f"/usr/bin/footprint -p {pid}", timeout=10)
    if rc != 0:
        return None
    m = re.search(r"phys_footprint:\s*([\d.]+)\s*([KMG])B", out)
    if not m:
        return None
    v, unit = float(m.group(1)), m.group(2)
    return v / 1024 if unit == "K" else v if unit == "M" else v * 1024


def top_holders(limit=8, candidates=40):
    """Who is holding the memory, by process name, largest first.

    Runs only when the band is not ok, because it is the postmortem that was
    missing: on 2026-09-09 the swap went to 41GB and no instrument anywhere
    recorded a single per-process number, so the culprit could not be named
    afterwards from any log on the machine.

    RANKED BY phys_footprint, NOT RSS. RSS was the instrument here until
    2026-09-24 and it did not merely understate -- it INVERTED the order, which
    is the one thing this line exists to get right. Measured that morning at
    swap 13.9GB: RSS ranked `bun 1.3GB x42` above `java 0.8GB x3`, while the
    two Gradle/Kotlin daemons actually held 11.0GB and 4.8GB between them and
    every bun server together held 1.7GB. A reader who acted on that line would
    have gone after the wrong process, and nobody would have found the 15.8GB.

    RSS still picks the CANDIDATES, because reading footprint for every process
    costs too much at a 120s cadence. A process swapped out so hard it leaves
    the top `candidates` by RSS is the known blind spot of doing it this way.
    """
    out, rc = sh("/bin/ps -axo rss=,pid=,comm=", timeout=15)
    if rc != 0:
        return "ps failed"
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            rss, pid = int(parts[0]), parts[1]
        except ValueError:
            continue
        rows.append((rss, pid, parts[2].strip().rsplit("/", 1)[-1]))
    rows.sort(reverse=True)

    agg, measured = {}, 0
    for rss, pid, name in rows[:candidates]:
        mb = phys_footprint_mb(pid)
        if mb is None:
            mb = rss / 1024.0          # fall back to RSS for this one process
        else:
            measured += 1
        cur = agg.get(name, [0.0, 0])
        cur[0] += mb
        cur[1] += 1
        agg[name] = cur

    if measured == 0:
        # Three states, not two: say the instrument could not run rather than
        # letting an RSS-only ranking read as a footprint ranking.
        return "footprint unavailable -- RSS ranking only: " + " · ".join(
            f"{n} {v[0] / 1024:.1f}GB x{v[1]}"
            for n, v in sorted(agg.items(), key=lambda kv: -kv[1][0])[:limit])

    ranked = sorted(agg.items(), key=lambda kv: -kv[1][0])[:limit]
    return " · ".join(f"{n} {v[0] / 1024:.1f}GB x{v[1]}"
                           for n, v in ranked if v[0] > 100)


def chrome_cause(rows, me):
    """Is Chrome the top memory holder among `me`'s processes?

    All of a user's Chrome processes (main, Helper, Renderer, GPU) count as one
    holder: to the person fixing it Chrome is one program, and split by helper
    name it would rank below a single large claude session. Returns None when
    Chrome is not the top holder. Names only; never acts.
    """
    if not rows:
        return None
    totals = {}
    for r in rows:
        if r["user"] != me:
            continue
        key = "chrome" if is_chrome(r["comm"]) else r["comm"].rsplit("/", 1)[-1]
        totals[key] = totals.get(key, 0) + r["rss_kb"]
    if not totals or max(totals, key=totals.get) != "chrome":
        return None
    renderers = sum(1 for r in rows
                    if r["user"] == me and is_chrome_renderer(r["comm"]))
    return {"gb": round(totals["chrome"] / 1024 / 1024, 1),
            "renderers": renderers}


def find_runaway_renderers(rows):
    """Chrome renderers (any user) with >RUNAWAY_CPU_SEC of CPU time at a
    >RUNAWAY_CPU_FRACTION average. A row with unreadable times is skipped:
    unknown is not runaway."""
    out = []
    for r in rows or []:
        if not is_chrome_renderer(r["comm"]):
            continue
        cpu, wall = r.get("cpu_sec"), r.get("wall_sec")
        if not cpu or not wall:
            continue
        if cpu > RUNAWAY_CPU_SEC and cpu / wall > RUNAWAY_CPU_FRACTION:
            out.append({"pid": r["pid"], "user": r["user"],
                        "cpu_h": round(cpu / 3600, 1),
                        "avg_pct": round(100 * cpu / wall)})
    return out


def row_epoch(row):
    if row.get("epoch"):
        return row["epoch"]
    try:
        return time.mktime(time.strptime(row.get("at") or "", "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def read_history(limit=400):
    """The last `limit` history rows (2h is ~60 rows at the 2-minute cadence).
    [] when there is none yet -- swap_trend reports that as unknown, not flat."""
    try:
        with open(HISTORY) as f:
            lines = f.readlines()[-limit:]
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _span_text(sec):
    mins = int(round(sec / 300.0)) * 5
    return f"{mins // 60}h" if mins % 60 == 0 else f"{mins}m"


def swap_trend(rows, swap_gb, now):
    """Swap's direction over the last ~2h, from history rows.

    Returns {"band", "text"}. band is "unknown" (loud, reason in `text`) when
    there is too little history or no current reading -- never "ok" by
    default, because "flat" and "cannot see" are different states. "Rising"
    means the rise over the window is meaningful AND swap has not started
    falling over the last 30 minutes.
    """
    if swap_gb is None:
        return {"band": "unknown", "text": "swap trend unknown (no swap reading)"}
    pts = []
    for r in rows:
        e, g = row_epoch(r), r.get("swap_gb")
        if e is not None and g is not None and now - SWAP_TREND_WINDOW_SEC <= e <= now:
            pts.append((e, g))
    pts.sort()
    if not pts or now - pts[0][0] < SWAP_TREND_MIN_SPAN_SEC:
        have = _span_text(now - pts[0][0]) if pts else "0m"
        return {"band": "unknown",
                "warming": True,     # waiting for samples, not unreadable
                "text": f"swap trend unknown (only {have} of history)"}
    span = now - pts[0][0]
    rise = swap_gb - pts[0][1]
    recent = [g for e, g in pts if e >= now - 30 * 60]
    falling = bool(recent) and swap_gb < max(recent) - 0.3
    bnd = band(rise, *SWAP_TREND_GB)
    if bnd != "ok" and falling:
        bnd = "ok"
    word = "rising" if bnd != "ok" else ("falling" if falling else "flat")
    return {"band": bnd, "rise_gb": round(rise, 2), "span_sec": int(span),
            "text": f"swap {rise:+.1f}GB in {_span_text(span)}, {word}"}


def paging_band(ins, outs, pagein_high_runs=0, swap_gb=None):
    """The paging band for a page-in and a page-out rate in MB/s.

    Page-outs rate on PAGING_MB_S: the page-out rate plus the two-way part of
    the page-ins (warn at 50MB/s, critical at 150). Page-ins backed by
    page-outs also rate on PAGEIN_ONLY_MB_S, counted up to PAGEIN_PER_PAGEOUT
    times the page-out rate (5MB/s out is enough for page-ins to warn, 7.5
    for critical).

    Page-ins alone rate WARN, never critical, and only when sustained: at or
    above PAGEIN_SUSTAINED_MB_S on PAGEIN_SUSTAINED_RUNS runs in a row
    (`pagein_high_runs`, this run included) while swap is at or above
    PAGEIN_SWAP_GB. One high run rates nothing: page-ins with no page-outs
    are usually memory being read back after pressure ended, and on
    2026-11-13 130-200MB/s in with 0 out flipped this band between warn and
    critical five times in 20 minutes. Sustained with swap past half of RAM
    they are a stall in progress (one hung at 140MB/s in, 0 out). An
    unreadable swap figure cannot confirm that, so it rates nothing here; it
    is reported as unreadable instead.
    """
    two_way = band(outs + min(ins, outs), *PAGING_MB_S)
    backed = band(min(ins, outs * PAGEIN_PER_PAGEOUT), *PAGEIN_ONLY_MB_S)
    sustained = (pagein_high_runs >= PAGEIN_SUSTAINED_RUNS
                 and swap_gb is not None and swap_gb >= PAGEIN_SWAP_GB)
    return max(two_way, backed, "warn" if sustained else "ok", key=RANK.get)


def paging_rate(prev, cur, prev_high_runs=0):
    """Page-in and page-out throughput in MB/s between two metric snapshots,
    and the band paging_band gives them.

    Returns {"band", "text", "pagein_high_runs"}; the text always prints both
    rates. `prev_high_runs` is the last run's `pagein_high_runs`: how many
    runs in a row page-ins have been at or above PAGEIN_SUSTAINED_MB_S. The
    caller saves the new count for the next run; a run more than
    PAGEIN_RUN_GAP_SEC after the last one starts the count again. Band
    "unknown" says why and restarts the count. With no vm_stat reading the
    rate is unreadable; with no previous sample, a stale one or reset
    counters it is only waiting for its next sample ("warming"). Page-outs,
    and sustained page-ins with swap high, are what load per core does not
    show: the machine is waiting on the disk, not computing.
    """
    def unk(why, warming=True):
        return {"band": "unknown", "text": f"paging rate unknown ({why})",
                "pagein_high_runs": 0, "warming": warming}
    keys = ("pageins", "pageouts", "epoch")
    if any(cur.get(k) is None for k in keys):
        return unk("no vm_stat reading", warming=False)
    if not prev or any(prev.get(k) is None for k in keys):
        return unk("no previous sample")
    dt = cur["epoch"] - prev["epoch"]
    if dt <= 0 or dt > PAGING_MAX_GAP_SEC:
        return unk("previous sample stale")
    dins, douts = cur["pageins"] - prev["pageins"], cur["pageouts"] - prev["pageouts"]
    if dins < 0 or douts < 0:
        return unk("counters reset")
    size = cur.get("pagesize") or 16384
    ins, outs = dins * size / dt / 1024 ** 2, douts * size / dt / 1024 ** 2
    before = prev_high_runs if dt <= PAGEIN_RUN_GAP_SEC else 0
    runs = before + 1 if ins >= PAGEIN_SUSTAINED_MB_S else 0
    return {"band": paging_band(ins, outs, runs, cur.get("swap_gb")),
            "in_mb_s": round(ins, 1), "out_mb_s": round(outs, 1),
            "pagein_high_runs": runs,
            "text": f"paging {ins:.0f}MB/s in, {outs:.0f}MB/s out"}


def describe_cause(chrome, runaways):
    """Alert fragments naming the cause. Suggests; never acts."""
    parts = []
    if chrome:
        parts.append(f"Chrome is the top memory holder: {chrome['gb']}GB across "
                     f"{chrome['renderers']} renderers -- try {CHROME_FIX}")
    for r in runaways:
        parts.append(f"runaway tab: Chrome renderer pid {r['pid']} (user "
                     f"{r['user']}) {r['cpu_h']}h CPU at {r['avg_pct']}% average")
    return parts


def alert_items(bands, chrome, runaways):
    """What an alert would name, as {cause: band}: every warn or critical band,
    Chrome as the top holder, and each runaway pid."""
    items = {k: v for k, v in bands.items() if v in BAD}
    if chrome:
        items["cause: chrome"] = "warn"
    for r in runaways or ():
        items[f"runaway pid {r['pid']}"] = "warn"
    return items


def settle_bands(exact, held, prev):
    """Hold each band at its previous level until the reading has really left
    it. Returns (settled bands, pending counts).

    `exact` are this run's bands with every threshold as written; `held` are
    the same readings graded with the leaving margin (grade with prev_bands).
    A band drops to `held` after DEESCALATE_RUNS runs in a row below the
    previous band, and to `exact` after LONG_BELOW_RUNS such runs: a value
    that sits just under a line for half an hour has left it, margin or not.
    Getting worse takes effect at once. "unknown" also takes effect at once:
    it is printed as unknown, never shown as the band it replaced. `prev` is
    the prior state (its `bands` and `band_pending`).
    """
    prev_bands = prev.get("bands") or {}
    counts = prev.get("band_pending") or {}
    settled, pending = {}, {}
    for name, raw in exact.items():
        was = prev_bands.get(name)
        if raw == "unknown" or was not in BAD or RANK[raw] >= RANK[was]:
            settled[name] = raw
            continue
        n = counts.get(name, 0) + 1
        soft = held.get(name, raw)
        if soft == "unknown" or RANK[soft] > RANK[was]:
            soft = was
        if n >= LONG_BELOW_RUNS:
            settled[name] = raw
        elif n >= DEESCALATE_RUNS and RANK[soft] < RANK[was]:
            settled[name] = soft
            if RANK[soft] > RANK[raw]:
                pending[name] = n
        else:
            settled[name], pending[name] = was, n
    return settled, pending


def worst_band(bands):
    return max(bands.values(), key=lambda b: RANK[b])


def _is_num(x):
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and x == x and abs(x) != float("inf"))


def _is_count(x):
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def _is_band(x):
    return isinstance(x, str) and x in RANK


def sanitize_state(state):
    """(state, problem): the saved state if every part the guard reads has the
    shape it expects, else ({}, why). A damaged state file must cost one alert
    memory, not every run: the state is read before loop revival, the orphan
    reap and save_state, so a raise there would stop all three for good.
    main() also catches anything this misses and starts from empty state.
    """
    def bad(why):
        return {}, f"state unreadable ({why}) -- starting from empty state"

    if not isinstance(state, dict):
        return bad("not a JSON object")
    for key in ("bands", "band_pending", "metrics", "unknown_runs", "unreadable"):
        if key in state and not isinstance(state[key], dict):
            return bad(f"{key} is not an object")
    if not all(_is_band(v) for v in (state.get("bands") or {}).values()):
        return bad("bands holds a value that is not a band")
    for key in ("band_pending", "unknown_runs", "unreadable"):
        if not all(_is_count(v) for v in (state.get(key) or {}).values()):
            return bad(f"{key} holds a value that is not a count")
    for key in ("alerted_at", "notified_at"):
        if key in state and not _is_num(state[key]):
            return bad(f"{key} is not a number")
    for key in ("epoch", "pageins", "pageouts", "pagesize"):
        v = (state.get("metrics") or {}).get(key)
        if v is not None and not _is_num(v):
            return bad(f"metrics.{key} is not a number")
    if "pagein_high_runs" in state and not _is_count(state["pagein_high_runs"]):
        return bad("pagein_high_runs is not a count")
    down = state.get("loops_down", [])
    if not isinstance(down, list) or not all(isinstance(x, str) for x in down):
        return bad("loops_down is not a list of names")
    if "reported" in state:
        rep = state["reported"]
        if not isinstance(rep, dict):
            return bad("reported is not an object")
        for name, e in rep.items():
            if not (isinstance(e, dict) and _is_band(e.get("band"))
                    and _is_num(e.get("at"))
                    and _is_count(e.get("gone", 0))
                    and (e.get("bucket") is None or _is_num(e["bucket"]))):
                return bad(f"reported entry {name!r} is malformed")
    elif state.get("notified_sig"):
        # The version before the alert memory wrote null here until its first
        # alert, so null or "" is "no alert yet", not damage.
        sig = state["notified_sig"]
        try:
            parsed = json.loads(sig) if isinstance(sig, str) else None
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            return bad("notified_sig is not a JSON object in a string")
    return state, None


def _alert_memory(prev, now):
    """(reported, alert_open, alerted_at) from the prior state.

    A stored time later than `now` means the clock stepped back. It is set to
    0, which reads as expired: left as it is, every window measured from it
    would stay shut until the clock caught up, a day or more of silence.
    """
    def past(t):
        return t if t <= now else 0

    if "reported" in prev:
        reported = {k: dict(v, at=past(v["at"])) for k, v in prev["reported"].items()}
        return (reported, bool(prev.get("alert_open")),
                past(prev.get("alerted_at", 0)))
    # State written before this memory existed: take what its last alert named
    # as already reported, so the first run after an upgrade does not resend.
    at = past(prev.get("notified_at", 0))
    reported = {k: {"band": v, "at": at}
                for k, v in (prev.get("bands") or {}).items() if v in BAD}
    sig = json.loads(prev.get("notified_sig") or "{}")
    if reported and sig.get("chrome"):
        reported["cause: chrome"] = {"band": "warn", "at": at}
    pids = sig.get("runaways") if isinstance(sig.get("runaways"), list) else []
    for pid in pids if reported else []:
        reported[f"runaway pid {pid}"] = {"band": "warn", "at": at}
    return reported, bool(reported), at


def decide_alert(prev, bands, trend, chrome, runaways, now, causes_known=True,
                 warming=()):
    """Why to send this run's alert, or None to stay quiet, plus the alert
    memory to save. Returns (reason, memory).

    `prev` is the prior state; `bands` are this run's settled bands. The memory
    is `reported` ({cause: {"band", "at"}}: what the last alerts named),
    `alert_open` (an alert went out and no recovery has) and `alerted_at`.
    `causes_known` is False when the process table could not be read, so a
    missing Chrome or runaway cause is not taken as gone. `warming` names the
    readings whose "unknown" only means "waiting for samples".

    - A cause not in `reported`, or at a worse band than it was reported at,
      sends at once: "escalated" when the worst band is new, else "changed".
    - A cause already reported at this band or worse does not send for
      ALERT_CAP_SEC. Once its entry is that old: if the cause is now lower,
      the entry is dropped or lowered, so the next rise sends at once; if the
      cause fell and came back inside the window, it is sent again now (the
      30-minute cap, not a 2-hour silence on a second episode).
    - A larger whole-GB swap rise than the one reported sends, but not within
      ALERT_CAP_SEC of the last alert. The trend flipping between rising and
      falling changes no bucket upward and sends nothing by itself.
    - Chrome as top holder and a runaway pid are forgotten only after
      DEESCALATE_RUNS runs without them, and only past ALERT_CAP_SEC.
    - Otherwise an alert that still stands is resent every
      RENOTIFY_UNCHANGED_SEC.
    - A reading that has read "unknown" for DEESCALATE_RUNS runs in a row is
      a cause of its own ("unreadable: <reading>"): new, it sends at once, and
      it is resent every RENOTIFY_UNCHANGED_SEC while it stands, whether or
      not any band is warn or critical. It stops standing after
      DEESCALATE_RUNS readable runs in a row, so a reading that fails most of
      the time is one standing cause. A reading in `warming` neither counts
      toward it nor clears it. Its end is not announced.
    - "recovered" is sent once, for warn and critical causes only: when no
      band is warn or critical, the last alert is at least ALERT_CAP_SEC old,
      and no reported band now reads "unknown" (unknown is not recovery). A
      different reading that stands unreadable does not hold it back.

    Before 2026-11-13 this compared against the previous RUN's band and the
    previous ALERT's cause set, so two causes taking turns, or one cause
    dipping for a single run, each read as new: nine alerts in 33 minutes.
    """
    reported, is_open, alerted_at = _alert_memory(prev, now)
    counts = prev.get("unknown_runs") or {}
    stood = prev.get("unreadable") or {}     # {reading: readable runs in a row}
    unknown_runs, standing = {}, {}
    for name, b in bands.items():
        if name in warming:
            if name in stood:
                standing[name] = stood[name]
        elif b == "unknown":
            unknown_runs[name] = counts.get(name, 0) + 1
            if name in stood or unknown_runs[name] >= DEESCALATE_RUNS:
                standing[name] = 0
        elif name in stood and stood[name] + 1 < DEESCALATE_RUNS:
            standing[name] = stood[name] + 1
    unreadable = sorted(standing)
    any_bad = any(v in BAD for v in bands.values())
    items = alert_items(bands, chrome if any_bad else None, runaways)
    for name in unreadable:
        items[UNREADABLE + name] = "unknown"
    for name in list(reported):
        entry, cur = reported[name], items.get(name)
        if name in bands:
            if bands[name] == "unknown":
                continue
            below = cur is None or RANK[cur] < RANK[entry["band"]]
            if below:
                entry["lapsed"] = True
        else:
            if not causes_known and not name.startswith(UNREADABLE):
                continue
            entry["gone"] = entry.get("gone", 0) + 1 if cur is None else 0
            below = entry["gone"] >= DEESCALATE_RUNS
        if now - entry["at"] < ALERT_CAP_SEC:
            continue
        if below and cur is None:
            del reported[name]
        elif below:
            reported[name] = {"band": cur, "at": entry["at"]}
        elif entry.get("lapsed"):
            del reported[name]

    rise = trend.get("rise_gb")
    bucket = (int(rise) if rise is not None and bands.get("swap trend") in BAD
              else None)

    reason = None
    if any_bad or unreadable:
        news = [k for k, b in items.items()
                if k not in reported or RANK[b] > RANK[reported[k]["band"]]]
        trend_entry = reported.get("swap trend") or {}
        old_bucket = trend_entry.get("bucket")
        if news:
            top = max((RANK[e["band"]] for e in reported.values()), default=0)
            reason = "escalated" if RANK[worst_band(bands)] > top else "changed"
        elif (bucket is not None and old_bucket is not None
              and bucket > old_bucket and now - alerted_at >= ALERT_CAP_SEC):
            reason = "changed"
        elif now - alerted_at > RENOTIFY_UNCHANGED_SEC:
            reason = "unchanged-resend"
        if reason:
            for name, b in items.items():
                old = reported.get(name)
                if old and RANK[b] < RANK[old["band"]]:
                    continue        # reported worse, still inside its window
                reported[name] = {"band": b, "at": now}
            if bucket is not None and "swap trend" in reported:
                reported["swap trend"]["bucket"] = max(bucket, old_bucket or 0)
            elif old_bucket is not None and "swap trend" in reported:
                reported["swap trend"]["bucket"] = old_bucket
            is_open, alerted_at = is_open or any_bad, now
        elif bucket is not None and trend_entry and old_bucket is None:
            trend_entry["bucket"] = bucket    # entry from before buckets were kept
    if reason is None and not any_bad and is_open:
        blocked = any(bands.get(k) == "unknown" for k in reported)
        if not blocked and now - alerted_at >= ALERT_CAP_SEC:
            reason, is_open = "recovered", False
            reported = {k: v for k, v in reported.items()
                        if k.startswith(UNREADABLE) and k in items}
    return reason, {"reported": reported, "alert_open": is_open,
                    "alerted_at": alerted_at, "unknown_runs": unknown_runs,
                    "unreadable": standing}


def assess(prev, m, trend, paging, chrome, runaways, now, causes_known=True):
    """One run's verdict from its readings and the prior state: grade, settle
    the bands, decide whether to send. main() and the tests both go through
    here. Returns {"worst", "bands", "live", "unreadable", "reason", "memory",
    "state_problem"}: `bands` are the settled bands the decision used, `live`
    the bands as they read on this run (what an alert names), `unreadable`
    the readings standing as unreadable, `memory` what main() must save for
    the next run, `state_problem` why `prev` was thrown away (or None).

    A previous run older than STATE_FRESH_SEC holds nothing: after a sleep or
    a reboot the last bands say nothing about this run. The alert memory is
    kept; it carries its own clock.
    """
    prev, problem = sanitize_state(prev)
    last = (prev.get("metrics") or {}).get("epoch")
    fresh = prev if last is not None and 0 <= now - last <= STATE_FRESH_SEC else {}
    _, live = grade(m, trend, paging, runaways)
    _, held = grade(m, trend, paging, runaways, fresh.get("bands"))
    bands, pending = settle_bands(live, held, fresh)
    warming = [name for name, r in (("swap trend", trend), ("paging", paging))
               if (r or {}).get("warming")]
    reason, memory = decide_alert(prev, bands, trend, chrome, runaways, now,
                                  causes_known, warming)
    memory["band_pending"] = pending
    memory["pagein_high_runs"] = (paging or {}).get("pagein_high_runs", 0)
    return {"worst": worst_band(bands), "bands": bands, "live": live,
            "unreadable": sorted(memory["unreadable"]), "reason": reason,
            "memory": memory,
            "state_problem": problem}


def alert_title(verdict):
    """(worst, text) for an alert: the bands as they read on THIS run, then
    each unreadable reading. A held band is for deciding whether to send;
    printed, it would call a reading critical that the figures beside it show
    is not. With no warn or critical band the worst is "unknown"."""
    named = verdict["live"]
    if not any(v in BAD for v in named.values()):
        named = verdict["bands"]
    parts = [f"{k} {v}" for k, v in named.items() if v in BAD]
    worst = worst_band(named) if parts else "unknown"
    parts += [f"{k} unreadable" for k in verdict["unreadable"]]
    return worst, ", ".join(parts)


# --------------------------------------------------------------------------
# Orphaned headless Chrome reaper
# --------------------------------------------------------------------------
#
# A throwaway headless Chrome launched by an agent run (screenshots, a
# ui:shot-style helper) is meant to die with the run that launched it. When
# that run is SIGKILLed -- a Bash tool timeout, a stopped agent session --
# Chrome never gets the signal that would make it clean up after itself, and
# macOS reparents it to launchd (pid 1). It then sits there holding memory
# until somebody notices.
#
# The matching predicate mirrors
# claude-live-feedback-plugin/scripts/chrome-orphans.ts findOrphans() --
# a process is an orphan only if ALL of:
#   - it runs `--headless` (Bryan's own Chrome never does, and must never be
#     touched)
#   - its `--user-data-dir=` sits inside a temp directory (TMPDIR,
#     /var/folders/..., /tmp, /private/tmp) -- never a real profile
#   - its parent is pid 1 -- a live run's Chrome is parented to that run, so
#     no live run's browser can ever match this
#   - it is older than CHROME_ORPHAN_MIN_AGE_SEC -- so the reaper never races
#     a launcher's own cleanup mid-shutdown
#
# Each check is load-bearing on its own; test_fleet_guard.py proves removing
# any one of them changes what gets matched, not just asserts the fixtures.

CHROME_ORPHAN_MIN_AGE_SEC = 10 * 60   # matches chrome-orphans.ts ORPHAN_REAP_AGE_MS
CHROME_HEADLESS_FLAG = "--headless"


def parse_ps_etime(raw):
    """ps `etime`, `[[dd-]hh:]mm:ss`, to seconds. None if it does not parse."""
    m = re.match(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)$", (raw or "").strip())
    if not m:
        return None
    dd, hh, mm, ss = m.groups()
    dd, hh = int(dd or 0), int(hh or 0)
    return ((dd * 24 + hh) * 60 + int(mm)) * 60 + int(ss)


def is_temp_dir_path(path):
    """True if `path` sits inside a temp directory -- the user's TMPDIR,
    /var/folders/..., /tmp, /private/tmp, or the sessions' own scratch folder
    (`session_tmp_dir` in the local block). A profile anywhere else is never
    a reap candidate, however old or headless the process running it is."""
    if not path:
        return False
    roots = {"/tmp", "/private/tmp", "/var/folders"}
    tmpdir_env = os.environ.get("TMPDIR")
    if tmpdir_env:
        roots.add(tmpdir_env.rstrip("/"))
    roots.add(tempfile.gettempdir().rstrip("/"))
    if SESSION_TMP_DIR:
        roots.add(os.path.expanduser(SESSION_TMP_DIR).rstrip("/"))
    norm = path.rstrip("/")
    return any(norm == r or norm.startswith(r + "/") for r in roots if r)


def find_chrome_orphans(ps_output, min_age_sec=CHROME_ORPHAN_MIN_AGE_SEC):
    """The orphaned headless Chromes in a `ps -Ao pid=,ppid=,etime=,command=`
    listing. Matches the four criteria described above; mirrors
    chrome-orphans.ts findOrphans() field-for-field, minus its
    project-specific PROFILE_PREFIX scoping (there is no equivalent prefix
    here, so every temp-dir profile is in scope).

    `ps_output` being `None` is a caller error, not an empty listing --
    reap_orphaned_chromes is where "ps could not be read" is kept loud and
    distinct from "ps was read and found nothing."
    """
    out = []
    for line in (ps_output or "").splitlines():
        m = re.match(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)$", line)
        if not m:
            continue
        pid, ppid, etime, command = m.groups()
        if int(ppid) != 1:
            continue
        if CHROME_HEADLESS_FLAG not in command:
            continue
        if "chrome" not in command.lower():
            continue
        prof = re.search(r"--user-data-dir=(\S+)", command)
        if not prof or not is_temp_dir_path(prof.group(1)):
            continue
        age = parse_ps_etime(etime)
        if age is None or age < min_age_sec:
            continue
        out.append({"pid": int(pid), "profile": prof.group(1), "age_sec": age,
                    "command": command})
    return out


def _list_processes_wide():
    """`ps -Ao pid=,ppid=,etime=,command=`, or None if `ps` could not be read.

    None, not "", on failure -- an empty string would parse to zero orphans,
    indistinguishable from a clean machine. This is the "could not look"
    state and it must stay loud all the way out to the caller.
    """
    out, rc = sh("/bin/ps -Ao pid=,ppid=,etime=,command=", timeout=15)
    return out if rc == 0 else None


def process_rss_mb(pid):
    """RSS for one pid in MB, or None if `ps` has nothing for it (already exited)."""
    out, rc = sh(f"/bin/ps -o rss= -p {pid}", timeout=5)
    if rc != 0 or not out.strip():
        return None
    try:
        return round(int(out.strip().splitlines()[0]) / 1024, 1)
    except ValueError:
        return None


def reap_orphaned_chromes(list_processes=None, min_age_sec=CHROME_ORPHAN_MIN_AGE_SEC,
                          dry_run=False, log=print):
    """Kill every orphaned headless Chrome `find_chrome_orphans` names (its
    helper children go with it -- they are parented to the main process, not
    to pid 1, so killing the main process takes them down too) and log each
    kill with pid, profile dir and memory size.

    Returns `(orphans, killed)`. `orphans` is `None` when `ps` could not be
    read at all, so a caller can tell "looked, found nothing" (`[]`) from
    "could not look" (`None`) -- never collapse the two into a silent zero.
    """
    list_fn = list_processes or _list_processes_wide
    raw = list_fn()
    if raw is None:
        log("CHROME-REAP ps unreadable -- state UNKNOWN, not treating as clean")
        return None, []

    orphans = find_chrome_orphans(raw, min_age_sec=min_age_sec)
    killed = []
    for o in orphans:
        mb = process_rss_mb(o["pid"])
        size = f"{mb}MB" if mb is not None else "size unknown (process already gone?)"
        if dry_run:
            log(f"CHROME-REAP would kill pid {o['pid']} profile={o['profile']} "
                f"age={o['age_sec'] // 60}m rss={size}")
            continue

        # Re-check right before the kill: an orphan that exited since the
        # first listing may have handed its pid to an unrelated process. This
        # narrows the race to one `ps` call instead of the whole loop.
        raw2 = list_fn()
        if raw2 is None:
            log(f"CHROME-REAP could not re-verify pid {o['pid']} before kill -- skipping")
            continue
        still = any(x["pid"] == o["pid"] and x["profile"] == o["profile"]
                   for x in find_chrome_orphans(raw2, min_age_sec=min_age_sec))
        if not still:
            continue

        try:
            os.kill(o["pid"], signal.SIGKILL)
        except ProcessLookupError:
            continue
        except OSError as e:
            log(f"CHROME-REAP kill failed for pid {o['pid']}: {e}")
            continue
        killed.append(o)
        log(f"CHROME-REAP killed pid {o['pid']} profile={o['profile']} "
            f"age={o['age_sec'] // 60}m rss={size}")
    return orphans, killed


# Runaway agent-started processes (added 2026-12-14).
#
# A python, node, git, grep or rg that an agent session started can take the
# machine with it: a runaway script that grows without bound, or a search that
# pins several cores. Until this, the guard could name the pressure but a
# person had to find the process and stop it. The owner approved stopping them
# on 2026-12-14, inside a fixed scope:
#
#   - The command name is on AGENT_REAP_NAME (an allowlist, not a denylist).
#   - Its parent chain reaches a `claude` process. A process reparented to
#     pid 1 has lost that chain and is left alone: nothing else here can show
#     an agent started it.
#   - It belongs to the user the guard runs as. Another user's process cannot
#     be signalled from here anyway.
#   - Its memory is over AGENT_MEM_MB, read as phys_footprint (an RSS of 9MB
#     was measured beside a footprint of 3.7GB on one swapped-out node), OR its
#     CPU averaged over AGENT_CPU_PCT across at least AGENT_CPU_SUSTAIN_SEC
#     between two runs of the guard. A single reading is never enough: the
#     first run that sees a process only records its CPU time.
#
# Never touched, whatever the numbers say: `claude` itself, Chrome, bun (the
# workspaces server among them), anything under a system path, and the guard's
# own process and its parents. SIGTERM first, SIGKILL after AGENT_TERM_GRACE_SEC.
#
# Three outcomes, each said in the log and in the run line: stopped, could not
# stop (with why), checked and found nothing. "ps could not be read" is a
# fourth state of its own and never reads as "nothing found".

AGENT_REAP_NAME = re.compile(r"^(python(\d+(\.\d+)*)?|node|git|grep|ugrep|rg)$",
                             re.IGNORECASE)
# `ugrep` is listed because `grep` runs ugrep on this fleet's machines, so an
# agent's grep shows up under that name.
AGENT_SESSION_NAME = "claude"
AGENT_PROTECTED_PREFIXES = ("/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/")
AGENT_MEM_MB = 8 * 1024
AGENT_CPU_PCT = 400.0
AGENT_CPU_SUSTAIN_SEC = 120          # one guard interval: two runs, 2 minutes apart
AGENT_CPU_MAX_GAP_SEC = STATE_FRESH_SEC  # an older sample is not "in a row" (sleep)
AGENT_START_SLACK_SEC = 3            # etime is whole seconds; a pid's start can read 1-2s apart
AGENT_TERM_GRACE_SEC = 10
AGENT_KILL_WAIT_SEC = 3
AGENT_CMD_MAX = 120
AGENT_FAILED_RENOTIFY_SEC = RENOTIFY_UNCHANGED_SEC


def parse_agent_table(raw):
    """Rows from `ps -axo pid=,ppid=,user=,rss=,%cpu=,time=,etime=,stat=,comm=`.

    `comm` is last because it is a full path that can hold spaces. A row whose
    times do not parse keeps None for them; unknown is never read as zero.
    `zombie` marks a process that has exited and waits for its parent to
    collect it: it is gone, though `ps` still lists it.
    """
    rows = []
    for line in (raw or "").splitlines():
        parts = line.split(None, 8)
        if len(parts) < 9:
            continue
        try:
            pid, ppid, rss = int(parts[0]), int(parts[1]), int(parts[3])
            pcpu = float(parts[4])
        except ValueError:
            continue
        rows.append({"pid": pid, "ppid": ppid, "user": parts[2], "rss_kb": rss,
                     "pcpu": pcpu, "cpu_sec": parse_cpu_time(parts[5]),
                     "wall_sec": parse_ps_etime(parts[6]),
                     "zombie": parts[7].startswith("Z"),
                     "comm": parts[8].strip()})
    return rows


def read_agent_table():
    """The parsed table, or None if `ps` could not be read (never [] for that)."""
    out, rc = sh("/bin/ps -axo pid=,ppid=,user=,rss=,%cpu=,time=,etime=,stat=,comm=",
                 timeout=15)
    if rc != 0:
        return None
    return parse_agent_table(out)


def _base(comm):
    return (comm or "").rsplit("/", 1)[-1]


def agent_candidates(rows, me, protect=()):
    """The processes in `rows` that the agent reaper may judge: own user, an
    allowlisted name, not under a system path, and a `claude` process on the
    parent chain. `protect` holds pids that are never candidates (the guard
    and its parents). Each result carries `session_pid`, the nearest `claude`
    ancestor. Pure: reads nothing but its arguments.
    """
    by_pid = {r["pid"]: r for r in rows or []}
    protect = set(protect)
    out = []
    for r in rows or []:
        if r["pid"] in protect or r["user"] != me or r.get("zombie"):
            continue
        name, comm = _base(r["comm"]), r["comm"]
        if not AGENT_REAP_NAME.match(name):
            continue
        # Belt and braces: none of these can match the allowlist today, and a
        # future widening of it must still never reach them.
        if (name == AGENT_SESSION_NAME or name.lower() == "bun"
                or is_chrome(comm)
                or comm.startswith(AGENT_PROTECTED_PREFIXES)):
            continue
        session, seen, cur = None, set(), r["ppid"]
        while cur > 1 and cur not in seen and cur in by_pid:
            seen.add(cur)
            parent = by_pid[cur]
            if _base(parent["comm"]) == AGENT_SESSION_NAME:
                session = cur
                break
            cur = parent["ppid"]
        if session is None:
            continue
        out.append(dict(r, session_pid=session))
    return out


def _start_epoch(row, now):
    w = row.get("wall_sec")
    return None if w is None else now - w


def judge_agent_runaways(candidates, mem_mb, prev_samples, now,
                         mem_limit_mb=AGENT_MEM_MB, cpu_pct=AGENT_CPU_PCT,
                         sustain_sec=AGENT_CPU_SUSTAIN_SEC,
                         max_gap_sec=AGENT_CPU_MAX_GAP_SEC):
    """(runaways, samples). Pure.

    `mem_mb` maps pid -> (MB, source), source "footprint" or "rss".
    `prev_samples` is the last run's `samples`, keyed by str(pid). CPU is the
    CPU time used between two runs divided by the wall time between them, so
    it is an average over the whole interval, never one reading. A sample
    whose process started at a different time is a reused pid and is dropped.
    A process with unreadable times gets no CPU verdict: unknown is not high.
    """
    runaways, samples = [], {}
    prev_samples = prev_samples if isinstance(prev_samples, dict) else {}
    for c in candidates:
        pid = c["pid"]
        start = _start_epoch(c, now)
        mb, src = (mem_mb.get(pid) or (c["rss_kb"] / 1024.0, "rss"))
        cpu_avg, high_since = None, None
        if start is not None and c.get("cpu_sec") is not None:
            prev = prev_samples.get(str(pid))
            same = (isinstance(prev, dict)
                    and _is_num(prev.get("start")) and _is_num(prev.get("cpu"))
                    and _is_num(prev.get("at"))
                    and abs(prev["start"] - start) <= AGENT_START_SLACK_SEC)
            if same:
                gap = now - prev["at"]
                used = c["cpu_sec"] - prev["cpu"]
                if 0 < gap <= max_gap_sec and used >= 0:
                    cpu_avg = 100.0 * used / gap
                    if cpu_avg > cpu_pct:
                        hs = prev.get("high_since")
                        high_since = hs if _is_num(hs) else prev["at"]
            samples[str(pid)] = {"start": start, "cpu": c["cpu_sec"], "at": now,
                                 "high_since": high_since}
        reasons = []
        if mb > mem_limit_mb:
            reasons.append(f"memory {mb / 1024:.1f}GB > {mem_limit_mb / 1024:.1f}GB")
        if high_since is not None and now - high_since >= sustain_sec:
            reasons.append(f"cpu {cpu_avg:.0f}% > {cpu_pct:.0f}% for "
                           f"{int(round(now - high_since))}s")
        by_cpu = high_since is not None and now - high_since >= sustain_sec
        if reasons:
            runaways.append(dict(c, mem_mb=round(mb, 1), mem_src=src,
                                 cpu_avg=None if cpu_avg is None else round(cpu_avg),
                                 start=start, reason="; ".join(reasons),
                                 by_cpu=by_cpu))
    return runaways, samples


def read_footprints(pids):
    """pid -> (MB, "footprint") from one `footprint` call. A pid it could not
    read is left out, and the caller falls back to RSS for that one and says
    so. {} when the tool could not run at all."""
    if not pids:
        return {}
    args = " ".join(f"-p {int(p)}" for p in pids)
    out, _ = sh(f"/usr/bin/footprint --noCategories {args} 2>/dev/null", timeout=30)
    res = {}
    for m in re.finditer(r"\[(\d+)\]:.*?Footprint:\s*([\d.]+)\s*([KMG])B", out or ""):
        v, unit = float(m.group(2)), m.group(3)
        mb = v / 1024 if unit == "K" else v if unit == "M" else v * 1024
        res[int(m.group(1))] = (mb, "footprint")
    return res


def process_command(pid):
    """The command line of one pid, cut to AGENT_CMD_MAX and stripped of
    control characters, or None if it could not be read."""
    out, rc = sh(f"/bin/ps -o command= -p {int(pid)}", timeout=5)
    if rc != 0 or not out.strip():
        return None
    return short_command(out.strip().splitlines()[0])


_SECRET_PATTERNS = (
    # https://user:token@host
    (re.compile(r"(://)[^/\s@]+@"), r"\1***@"),
    # --token=X, --api-key X, --password=X, -p X is too broad and is left alone
    (re.compile(r"(--?[\w-]*(?:token|key|secret|passw(?:or)?d|auth|credential)"
                r"[\w-]*)(=|\s+)\S+", re.IGNORECASE), r"\1\2***"),
    # NAME_TOKEN=X as an inline environment assignment
    (re.compile(r"\b(\w*(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD|AUTH)\w*)=\S+",
                re.IGNORECASE), r"\1=***"),
    # Authorization: Bearer X
    (re.compile(r"\b(Bearer|Basic|token)\s+\S+", re.IGNORECASE), r"\1 ***"),
    # Token shapes that need no flag: sk-..., ghp_..., github_pat_..., xoxb-...
    (re.compile(r"\b(?:sk|pk|rk|gh[pousr]|github_pat|xox[abpr])[-_][A-Za-z0-9_-]{8,}"),
     "***"),
)


def short_command(text):
    """A command line for a report: control characters out, anything shaped
    like a credential masked (it goes to a log and to another agent's
    transcript), the program's folder dropped (a framework python's path
    alone is over 100 characters and pushed the script name off the end),
    then cut to AGENT_CMD_MAX."""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text or "").strip()
    for pat, sub in _SECRET_PATTERNS:
        text = pat.sub(sub, text)
    text = re.sub(r"^\S*/", "", text)
    return text[:AGENT_CMD_MAX] + ("..." if len(text) > AGENT_CMD_MAX else "")


def process_cwd(pid):
    """The working folder of one pid via lsof, or None. lsof reads the path
    from the kernel; it does not open the folder, so it works under launchd."""
    out, rc = sh(f"/usr/sbin/lsof -a -p {int(pid)} -d cwd -Fn", timeout=10)
    if rc != 0:
        return None
    for line in out.splitlines():
        if line.startswith("n"):
            return line[1:]
    return None


def guard_lineage():
    """This process and every parent: never a candidate. Matters when the
    guard is run by hand from an agent session, where it is itself a python
    under `claude`."""
    pids, cur = {os.getpid()}, os.getppid()
    for _ in range(64):
        if cur <= 1 or cur in pids:
            break
        pids.add(cur)
        out, rc = sh(f"/bin/ps -o ppid= -p {cur}", timeout=5)
        try:
            cur = int(out.strip()) if rc == 0 else 1
        except ValueError:
            break
    return pids


def _same_process(rows, me, protect, pid, start, now):
    """The candidate row for `pid` if it is still the same process (same start
    time) and still a candidate; else None."""
    for c in agent_candidates(rows, me, protect):
        if c["pid"] == pid:
            s = _start_epoch(c, now)
            if s is not None and start is not None \
                    and abs(s - start) <= AGENT_START_SLACK_SEC:
                return c
    return None


def stop_agent_runaways(runaways, me, protect, relist, footprints=None,
                        kill=None, sleep=None, clock=None, cwd_of=None,
                        command_of=None, mem_limit_mb=AGENT_MEM_MB,
                        grace_sec=AGENT_TERM_GRACE_SEC,
                        kill_wait_sec=AGENT_KILL_WAIT_SEC, log=print):
    """Stop each runaway: re-check it, SIGTERM, wait, SIGKILL if still there.

    Returns a list of outcomes, one per runaway, each a dict with `outcome`
    one of "stopped", "failed" (with `why`) or "gone" (exited, or no longer
    qualifies, before the stop). Every outcome is logged.
    """
    kill = kill or os.kill
    sleep = sleep or time.sleep
    clock = clock or time.time
    cwd_of = cwd_of or process_cwd
    command_of = command_of or process_command
    footprints = footprints or read_footprints
    results = []

    def alive(pid, start):
        rows = relist()
        if rows is None:
            return None                       # could not look
        for r in rows:
            if r["pid"] == pid:
                s = _start_epoch(r, clock())
                if s is None or abs(s - start) > AGENT_START_SLACK_SEC:
                    return False              # pid reused: ours is gone
                return not r.get("zombie")    # exited, parent not yet collected it
        return False

    def wait_gone(pid, start, secs):
        """True once gone, False if still there at the deadline, None if the
        last look could not be made."""
        deadline = clock() + secs
        while True:
            a = alive(pid, start)
            if a is False:
                return True
            if clock() >= deadline:
                return None if a is None else False
            sleep(0.5)

    for r in runaways:
        pid = r["pid"]
        cmd = command_of(pid) or _base(r["comm"])
        cwd = cwd_of(r["session_pid"]) or "unknown"
        cpu = "n/a" if r.get("cpu_avg") is None else f"{r['cpu_avg']}%"
        facts = (f"session={cwd} "
                 f"mem={r['mem_mb'] / 1024:.1f}GB({r['mem_src']}) cpu={cpu} "
                 f"reason={r['reason']}")
        # The log gets the (masked, shortened) command line. The hive message
        # gets the program name only: a command line can hold text an agent
        # fetched from outside, and the hive puts it in the team-lead's context.
        desc = f"pid {pid} cmd={cmd!r} {facts}"
        hive_desc = f"pid {pid} name={_base(r['comm'])} {facts}"
        res = dict(r, command=cmd, session_cwd=cwd, desc=desc, hive_desc=hive_desc)

        # Re-check right before the signal: the pid must still be the same
        # process, still a candidate, and (for memory) still over the line.
        rows = relist()
        if rows is None:
            log(f"AGENT-REAP could not stop {desc}: ps unreadable at the re-check")
            results.append(dict(res, outcome="failed", why="ps unreadable at the re-check"))
            continue
        if _same_process(rows, me, protect, pid, r["start"], clock()) is None:
            log(f"AGENT-REAP pid {pid} exited before the stop -- nothing done")
            results.append(dict(res, outcome="gone"))
            continue
        if not r.get("by_cpu"):
            mb = (footprints([pid]).get(pid) or (None,))[0]
            if mb is not None and mb <= mem_limit_mb:
                log(f"AGENT-REAP pid {pid} fell to {mb / 1024:.1f}GB by the "
                    f"re-check -- not stopped")
                results.append(dict(res, outcome="gone"))
                continue

        try:
            kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            log(f"AGENT-REAP pid {pid} exited before the stop -- nothing done")
            results.append(dict(res, outcome="gone"))
            continue
        except OSError as e:
            log(f"AGENT-REAP could not stop {desc}: SIGTERM failed: {e}")
            results.append(dict(res, outcome="failed", why=f"SIGTERM failed: {e}"))
            continue
        gone = wait_gone(pid, r["start"], grace_sec)
        if gone:
            log(f"AGENT-REAP stopped {desc} signal=SIGTERM")
            results.append(dict(res, outcome="stopped", signal="SIGTERM"))
            continue
        if gone is None:
            # No SIGKILL to a pid we cannot see: it may have been reused.
            log(f"AGENT-REAP could not stop {desc}: SIGTERM sent, then ps "
                f"unreadable, so it is unknown whether it exited")
            results.append(dict(res, outcome="failed",
                                why="SIGTERM sent; exit could not be confirmed"))
            continue

        # Still there after the grace period, and wait_gone's last look just
        # matched its start time, so this pid is still the same process.
        try:
            kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            log(f"AGENT-REAP stopped {desc} signal=SIGTERM (late)")
            results.append(dict(res, outcome="stopped", signal="SIGTERM"))
            continue
        except OSError as e:
            log(f"AGENT-REAP could not stop {desc}: SIGKILL failed: {e}")
            results.append(dict(res, outcome="failed", why=f"SIGKILL failed: {e}"))
            continue
        gone = wait_gone(pid, r["start"], kill_wait_sec)
        if gone:
            log(f"AGENT-REAP stopped {desc} signal=SIGKILL after "
                f"{grace_sec}s of SIGTERM")
            results.append(dict(res, outcome="stopped", signal="SIGKILL"))
        else:
            why = ("still running after SIGKILL" if gone is False
                   else "SIGKILL sent; exit could not be confirmed")
            log(f"AGENT-REAP could not stop {desc}: {why}")
            results.append(dict(res, outcome="failed", why=why))
    return results


def reap_agent_runaways(prev_samples, now, me=None, protect=None, relist=None,
                        footprints=None, dry_run=False, log=print, **kw):
    """One pass: list, judge, stop. Returns a summary dict:

      status    "checked" or "unreadable" (ps could not be read; nothing was
                judged, and that is never "nothing found")
      checked   how many candidates were judged
      mem_src   "footprint", "rss" (footprint unreadable for all), or "mixed"
      results   the outcomes from stop_agent_runaways (empty when none qualified)
      samples   the CPU samples to keep for the next run

    Threshold keywords (mem_limit_mb, cpu_pct, sustain_sec, grace_sec, ...)
    pass through; the live test lowers them, production never does.
    """
    me = me or getpass.getuser()
    protect = guard_lineage() if protect is None else protect
    relist = relist or read_agent_table
    footprints = footprints or read_footprints
    rows = relist()
    if rows is None:
        log("AGENT-REAP ps unreadable -- state UNKNOWN, not treating as clean")
        return {"status": "unreadable", "checked": 0, "mem_src": None,
                "results": [], "samples": prev_samples or {}}
    cands = agent_candidates(rows, me, protect)
    mem = footprints([c["pid"] for c in cands])
    srcs = {"footprint" if c["pid"] in mem else "rss" for c in cands}
    mem_src = (srcs.pop() if len(srcs) == 1 else "mixed") if srcs else None
    judge_kw = {k: kw[k] for k in ("mem_limit_mb", "cpu_pct", "sustain_sec",
                                   "max_gap_sec") if k in kw}
    runaways, samples = judge_agent_runaways(cands, mem, prev_samples, now, **judge_kw)
    if dry_run:
        for r in runaways:
            log(f"AGENT-REAP would stop pid {r['pid']} {_base(r['comm'])} "
                f"mem={r['mem_mb'] / 1024:.1f}GB({r['mem_src']}) reason={r['reason']}")
        return {"status": "checked", "checked": len(cands), "mem_src": mem_src,
                "results": [], "would": runaways, "samples": samples}
    stop_kw = {k: kw[k] for k in ("kill", "sleep", "clock", "cwd_of", "command_of",
                                  "mem_limit_mb", "grace_sec", "kill_wait_sec")
               if k in kw}
    results = stop_agent_runaways(runaways, me, protect, relist,
                                  footprints=footprints, log=log, **stop_kw)
    return {"status": "checked", "checked": len(cands), "mem_src": mem_src,
            "results": results, "samples": samples}


def agent_reap_text(summary):
    """The short run-line text for one reap pass. Says which of the states
    it was, every run, so a missing line means the reaper did not run."""
    if summary is None:
        return "agent procs NOT CHECKED (reaper raised)"
    if summary["status"] == "unreadable":
        return "agent procs UNREADABLE (ps failed; not checked)"
    res = summary["results"]
    count = {o: sum(1 for r in res if r["outcome"] == o)
             for o in ("stopped", "failed", "gone")}
    text = f"agent procs {summary['checked']} checked"
    if summary.get("mem_src") in ("rss", "mixed"):
        text += f" (memory by {summary['mem_src']}: footprint unreadable)"
    if not res:
        return text + ", none over"
    parts = []
    if count["stopped"]:
        parts.append(f"stopped {count['stopped']}")
    if count["failed"]:
        parts.append(f"COULD NOT STOP {count['failed']}")
    if count["gone"]:
        parts.append(f"{count['gone']} exited or dropped before the stop")
    return text + ", " + ", ".join(parts)


def agent_reap_alert(summary, prev_failed, now):
    """(title, message, failed_memory) for the hive, or (None, None, memory)
    when there is nothing new to say. A stop is always news. A process that
    could not be stopped is news once, then again every
    AGENT_FAILED_RENOTIFY_SEC while it stands, so a stuck one does not wake
    the team-lead every two minutes.

    The memory is keyed by pid and holds the start time, matched within
    AGENT_START_SLACK_SEC: start is now minus a whole-second etime, so it
    moves by up to a second between runs. A pass that could not look (ps
    unreadable, or the reaper raised) keeps the memory as it was."""
    prev_failed = prev_failed if isinstance(prev_failed, dict) else {}
    if summary is None or summary.get("status") != "checked":
        return None, None, prev_failed
    res = summary.get("results") or []
    stopped = [r for r in res if r["outcome"] == "stopped"]
    failed = [r for r in res if r["outcome"] == "failed"]
    memory, fresh_failed = {}, []
    for r in failed:
        key, start = str(r["pid"]), r.get("start") or 0.0
        prev = prev_failed.get(key)
        held = (isinstance(prev, dict) and _is_num(prev.get("at"))
                and _is_num(prev.get("start"))
                and abs(prev["start"] - start) <= AGENT_START_SLACK_SEC
                and now - prev["at"] < AGENT_FAILED_RENOTIFY_SEC)
        if held:
            memory[key] = prev
        else:
            memory[key] = {"start": start, "at": now}
            fresh_failed.append(r)
    if not stopped and not fresh_failed:
        return None, None, memory
    # hive_desc, never desc: no command line goes into another agent's context.
    lines = [f"stopped ({r['signal']}) {r['hive_desc']}" for r in stopped]
    lines += [f"COULD NOT STOP ({r['why']}) {r['hive_desc']}" for r in fresh_failed]
    bits = []
    if stopped:
        bits.append(f"stopped {len(stopped)}")
    if fresh_failed:
        bits.append(f"could not stop {len(fresh_failed)}")
    title = f"Runaway agent process: {', '.join(bits)}"
    return title, " | ".join(lines), memory


# Leftover headless Chrome profiles on disk (added 2026-12-10).
#
# Chrome in headless mode, launched with no --user-data-dir, makes a scoped_dir*
# folder here and leaves it behind when the run is killed. 1,178 of them held
# 15GB of the boot disk. The owner approved deleting them daily: this folder
# only, scoped_dir* only, over a day old, and not open in any program. The
# owner's own profiles are in the sibling `Chrome` folder.
CHROME_HEADLESS_DIR = os.path.join(HOME, "Library", "Application Support",
                                   "Google", "Chrome-headless")
CHROME_SWEEP_MIN_AGE_SEC = 24 * 3600
CHROME_SWEEP_EVERY_SEC = 24 * 3600
CHROME_SWEEP_MAX_SEC = 60
CHROME_SWEEP_STAMP = os.path.join(STATE_DIR, "chrome-sweep.stamp")


def _list_open_paths():
    """Every path this user's processes have open, or None if lsof could not
    say. lsof exits 1 on a harmless warning, so 1 is accepted; a kill signal is
    not, because the list may be cut short. This process itself always has
    files open, so no names means it did not work."""
    try:
        r = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-w", "-F", "n", "-u",
                            str(os.getuid())],
                           capture_output=True, text=True, errors="replace",
                           timeout=60)
    except Exception:
        return None
    if r.returncode not in (0, 1):
        return None
    names = [ln[1:] for ln in r.stdout.splitlines() if ln.startswith("n/")]
    return names or None


def find_stale_profiles(root, open_paths, now, min_age_sec=CHROME_SWEEP_MIN_AGE_SEC):
    """The scoped_dir* folders in `root` that are old and not open. Raises
    OSError when `root` cannot be listed; a missing `root` is just empty."""
    # A redirected folder could point at something that is not ours to delete.
    if os.path.realpath(root) != root:
        raise OSError(f"{root} goes through a symlink")
    try:
        names = os.listdir(root)
    except FileNotFoundError:
        return []
    prefix = root.rstrip("/") + "/"
    in_use = {p[len(prefix):].split("/", 1)[0]
              for p in open_paths if p.startswith(prefix)}
    out = []
    for name in sorted(names):
        path = os.path.join(root, name)
        if not name.startswith("scoped_dir") or name in in_use:
            continue
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(st.st_mode) or now - st.st_mtime < min_age_sec:
            continue
        out.append(path)
    return out


def sweep_chrome_profiles(root=CHROME_HEADLESS_DIR, stamp=CHROME_SWEEP_STAMP,
                          now=None, list_open=_list_open_paths,
                          remove=shutil.rmtree, log=print,
                          clock=time.monotonic):
    """Once a day, delete stale headless profiles. Returns the number deleted,
    or None when it was not due or could not look. Could-not-look is logged,
    deletes nothing, and is retried on the next run."""
    now = time.time() if now is None else now
    try:
        if 0 <= now - os.stat(stamp).st_mtime < CHROME_SWEEP_EVERY_SEC:
            return None
    except FileNotFoundError:
        pass
    open_paths = list_open()
    if open_paths is None:
        log("CHROME-SWEEP could not read open files -- deleted nothing")
        return None
    try:
        stale = find_stale_profiles(root, open_paths, now)
    except OSError as e:
        log(f"CHROME-SWEEP could not read the folder -- deleted nothing: {e}")
        return None
    deleted, failed = 0, []
    stop_at = clock() + CHROME_SWEEP_MAX_SEC
    for path in stale:
        if clock() > stop_at:
            # No stamp, so the next run carries on from here.
            log(f"CHROME-SWEEP out of time: {deleted} deleted of {len(stale)}, "
                f"{len(failed)} failed -- the next run continues")
            return deleted
        try:
            remove(path)
            deleted += 1
        except OSError as e:
            failed.append(str(e))
    log(f"CHROME-SWEEP looked: {deleted} leftover profile(s) deleted, "
        f"{len(failed)} failed" + (f" (first: {failed[0]})" if failed else ""))
    try:
        with open(stamp, "w"):
            os.utime(stamp, (now, now))
    except OSError as e:
        log(f"CHROME-SWEEP could not write its stamp: {e}")
    return deleted


def grade(m, trend=None, paging=None, runaways=(), prev_bands=None):
    """Band per reading. `prev_bands` (the last run's bands) turns on the
    leaving margin in band(); without it every threshold is exact."""
    was = (prev_bands or {}).get
    bands = {
        "swap": band(m["swap_gb"], *SWAP_GB, prev=was("swap")),
        "memory": band(m["free_pct"], *FREE_PCT, higher_is_worse=False,
                       prev=was("memory")),
        "load": band(m["load_per_core"], *LOAD_PER_CORE, prev=was("load")),
        "orphan test workers": band(m["orphan_workers"], *ORPHAN_WORKERS,
                                    prev=was("orphan test workers")),
        "anon+compressed": band(m["anon_gb"], *ANON_GB,
                                prev=was("anon+compressed")),
        "boot disk free": band(m["boot_free_gb"], *BOOT_FREE_GB,
                               higher_is_worse=False,
                               prev=was("boot disk free")),
        "healthcheck freshness": band(m["healthcheck_age_min"],
                                      *HEALTHCHECK_STALE_MIN,
                                      prev=was("healthcheck freshness")),
        "swap trend": (trend or {}).get("band", "unknown"),
        "paging": (paging or {}).get("band", "unknown"),
        "runaway tab": "warn" if runaways else "ok",
    }
    # A swap level past the warn line says nothing new while the trend is known
    # to be flat or falling; on 2026-10-23 it re-warned all night on 8GB that
    # was draining. Critical stays absolute, and an unknown trend keeps the warn.
    if bands["swap"] == "warn" and (trend or {}).get("band") == "ok":
        bands["swap"] = "ok"
    return worst_band(bands), bands


def hive_broker_up():
    """True or False from the broker's /health; None when its address could
    not be read, which is neither."""
    if not HIVE_HEALTH:
        return None
    out, rc = sh(f"curl -s -m 3 {HIVE_HEALTH}")
    try:
        return rc == 0 and json.loads(out).get("status") == "ok"
    except Exception:
        return False


def loop_status():
    """Which monitor loops are alive.

    A missing server reports "down", not a separate un-revivable state. After a
    cold boot there is no server and both loops are down -- that is precisely
    the moment the guard exists for, and `new-session` starts a server on its
    own. Reporting it as "no-server" made the one case that matters the one
    case the guard refused to act on.
    """
    up = hive_broker_up()
    if up is None:
        # Not "down": down is revived, and reviving a broker this run cannot
        # even probe would restart a healthy one every two minutes. main()
        # reports it under its own banner, since nothing was found down either.
        broker = "no-config"
        print(f"  !! hive broker NOT CHECKED: {HIVE_URL_ERROR}")
    else:
        broker = "up" if up else "down"
    if not os.path.exists(TMUX):
        status = {name: "no-tmux" for name in LOOPS}
    else:
        out, rc = sh(f"{tmux()} ls")
        live = ({line.split(":", 1)[0] for line in out.splitlines() if ":" in line}
                if rc == 0 else set())
        status = {name: ("up" if name in live else "down") for name in LOOPS}
    status[HIVE_BROKER] = broker
    return status


def revive(name, command):
    """Start one loop and VERIFY it took. Returns (ok, detail).

    The verification is the point. A revive that only fires the command and
    reports success is the same false green this whole file exists to remove --
    it would report "restarted" forever while the session died on every attempt.
    """
    if not command:
        return False, (f"not restarted, {NO_PATH}: "
                       f"{REPO_ROOT_ERROR} {REPO_ROOT_FIX}")
    sh(f"{tmux()} kill-session -t {name}")        # best effort; may not exist
    out, rc = sh(f"{tmux()} new-session -d -s {name} {command}")
    if rc != 0:
        return False, f"new-session rc={rc} {out[:120]}"
    time.sleep(3)                                  # let it fail if it is going to
    out, rc = sh(f"{tmux()} has-session -t {name}")
    if rc != 0:
        return False, "session did not survive 3s -- loop script exited"
    if name == HIVE_BROKER and hive_broker_up() is not True:
        return False, "broker session is up but /health does not answer"
    pane, _ = sh(f"{tmux()} capture-pane -p -t {name}")
    return True, (pane.strip().splitlines() or ["(no output yet)"])[-1][:120]


def selftest(cold=False):
    """Prove the revival path from whatever context this is running in.

    Uses a decoy session name so it can be run against the live fleet without
    firing a real "monitor loop down" alert -- testing a monitor by breaking the
    thing it watches produces a false alarm someone has to chase.

    `cold=True` moves to a private socket with no server on it, so tmux has to
    start one. Without that the test rides an existing server started from a
    Terminal and proves nothing about the case this guard is for.
    """
    global TMUX_SOCKET
    name = "guard-selftest"
    if not CHECKOUTS_DIR:
        print(f"selftest NOT RUN: the checkout's path could not be read: "
              f"{REPO_ROOT_ERROR} {REPO_ROOT_FIX}")
        return 1
    if cold:
        TMUX_SOCKET = "-L guard-cold-probe"
        sh(f"{tmux()} kill-server")   # ensure no server on this socket
    # tmux gets this as three arguments and runs them without a shell of its
    # own, so the script is quoted once, with the folder quoted inside it.
    probe_cmd = "/bin/bash -c " + shlex.quote(
        f"ls {shlex.quote(CHECKOUTS_DIR)} "
        ">/dev/null 2>&1 && echo SECONDARY-VOLUME-READABLE "
        "|| echo SECONDARY-VOLUME-DENIED; sleep 30")
    print(f"selftest {time.strftime('%Y-%m-%dT%H:%M:%S')} euid={os.geteuid()}")
    ok, detail = revive(name, probe_cmd)
    print(f"  revive({name}) -> ok={ok} detail={detail!r}")
    print("  VERDICT: launchd CAN revive a loop with disk access"
          if ok and "READABLE" in detail else
          "  VERDICT: revival from this context will NOT give the loop disk "
          "access -- guard must notify instead of self-healing")
    sh(f"{tmux()} kill-server" if cold else f"{tmux()} kill-session -t {name}")
    return 0


HIVE_SEND = f"{HIVE_URL}/send-message" if HIVE_URL else None
HIVE_PEERS = f"{HIVE_URL}/list-peers" if HIVE_URL else None


def team_lead_dir():
    """The folder the Team Lead session runs in: TEAM_LEAD_DIR when it is set,
    otherwise the checkout's path. None when neither can be read."""
    return os.environ.get("TEAM_LEAD_DIR") or REPO_ROOT


def team_lead_stable_id():
    """The Team Lead session's stable_id, from the hive's own registry.

    Matched on the cwd rather than a hardcoded id, because the id changes when
    the session is respawned and the cwd does not. The cwd is the checkout's
    path, or TEAM_LEAD_DIR when that is set. Returns None when neither can be
    read; hive_alert() checks that first and says so.
    """
    if not HIVE_PEERS or not team_lead_dir():
        return None
    out, rc = sh(f"curl -s -m 5 -X POST {HIVE_PEERS} "
                 f"-H 'content-type: application/json' "
                 f"-d '{{\"scope\":\"machine\"}}'", timeout=10)
    if rc != 0:
        return None
    try:
        peers = json.loads(out)
    except Exception:
        return None
    root = os.path.realpath(os.path.expanduser(team_lead_dir()))
    matches = [p for p in peers if isinstance(p, dict) and p.get("stable_id")
               and p.get("cwd") and os.path.realpath(p["cwd"]) == root]
    if not matches:
        return None
    # A second session in the checkout gets a suffixed <id>-xxxx; prefer the
    # unsuffixed one, then the most recently seen.
    matches.sort(key=lambda p: str(p.get("last_seen") or ""), reverse=True)
    matches.sort(key=lambda p: "-" in str(p["stable_id"]))
    return matches[0]["stable_id"]


def hive_alert(title, message):
    """Put the alert in front of an AGENT, not only on the desktop.

    `notify` draws a macOS banner. Nothing reads a banner: on 2026-09-24 the
    guard sampled every 120s, correctly graded swap `critical`, and fired a
    banner at 10:43 that nobody saw, while the machine sat at 14.3GB of swap
    until the user said it was slow. The sampling was never the gap -- the
    delivery was.

    Returns "sent", "no-peer", "failed" or "no-config", and the caller records
    which. A silent failure here reads exactly like a quiet machine.
    "no-config" means the hive's address could not be read from this machine's
    local values, so nothing was sent.
    """
    if not HIVE_SEND:
        print(f"  !! HIVE ALERT NOT SENT: {HIVE_URL_ERROR}")
        return "no-config"
    if not team_lead_dir():
        print(f"  !! HIVE ALERT NOT SENT: the checkout's path could not be "
              f"read, so the Team Lead session cannot be found: "
              f"{REPO_ROOT_ERROR} {REPO_ROOT_FIX}")
        return "no-config"
    sid = team_lead_stable_id()
    if not sid:
        return "no-peer"
    payload = json.dumps({"from_id": "fleet-guard", "to_stable_id": sid,
                          "text": f"[fleet-guard] {title}. {message}"[:1200]})
    out, rc = sh(f"curl -s -m 5 -X POST {HIVE_SEND} "
                 f"-H 'content-type: application/json' "
                 f"-d {shlex.quote(payload)}", timeout=10)
    return "sent" if rc == 0 else "failed"


def loop_down_banner(names, reasons):
    """The banner for loops that are down and were not restarted.

    A banner shows NOTIFY_MAX characters, so what to do goes first and the
    whole text stays under the cut. The full reasons go to the log.
    """
    # Each loop is listed under its own reason. Those with no path share one
    # reason and one fix, which goes first; the rest follow with theirs.
    no_path = [n for n in names if NO_PATH in reasons.get(n, "")]
    others = [n for n in names if n not in no_path]
    text = ""
    if no_path:
        text = (f"Rerun scripts/install_healthcheck.py from the main checkout. "
                f"{', '.join(no_path)} down and not restarted: {NO_PATH}.")
    if others and text:
        # Short form, to leave the room to the reasons.
        room = NOTIFY_MAX - len(text) - sum(len(n) + 18 for n in others)
        each = max(0, room // len(others))
        text += " " + "; ".join(
            f"{n} not restarted: {reasons.get(n, '')[:each]}" for n in others)
    elif others:
        text = f"{', '.join(others)} not running and could not be restarted"
        given = [n for n in others if reasons.get(n)]
        if given:
            room = NOTIFY_MAX - len(text) - 3 - sum(len(n) + 4 for n in given)
            each = max(0, room // len(given))
            text += " (" + "; ".join(f"{n}: {reasons[n][:each]}" for n in given) + ")"
    return text


def notify(title, message):
    r = subprocess.run(
        ["osascript",
         "-e", "on run argv",
         "-e", 'display notification (item 1 of argv) with title '
               '(item 2 of argv) sound name "Basso"',
         "-e", "end run",
         message[:NOTIFY_MAX], title[:80]],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(f"  !! NOTIFY FAILED (rc={r.returncode}): {r.stderr.strip()[:200]}")
        return False
    return True


def load_state():
    """The saved state; {} when there is none yet; None when the file is there
    but cannot be read or parsed (sanitize_state then says so, once)."""
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception:
        return None


def save_state(state):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(STATE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        print(f"  !! could not write state: {e}")


def record_history(state):
    """Append one snapshot to a durable log. Never fails the run.

    `guard-state.json` is OVERWRITTEN every pass, so every number in it exists
    for one interval and is then gone. That is fine for "is the machine sick
    right now" and useless for the question actually being asked of it.

    Bryan's hardware decision (2026-09-16) is explicitly gated on a WEEK of
    measurements taken after the cheap fixes. Without this file that week does
    not accumulate anywhere: the metrics get computed on schedule, overwritten
    on schedule, and in seven days the decision would rest on whatever single
    sample happened to be sitting in the state file -- which is how the last
    hosting report ended up citing a 39.7%-degraded figure nobody could
    reproduce. Same failure family as a check that cannot tell "looked and
    found nothing" from "could not look": the instrument reads correctly and
    retains nothing, and the absence is silent.

    One flat line per run, append-only, no rotation here -- rotate_fleet_logs.py
    owns that. Metrics only: no process names, no paths, nothing about what the
    sessions were doing.
    """
    try:
        row = {"at": state.get("checked_at"), "band": state.get("band")}
        row.update(state.get("metrics") or {})
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(HISTORY, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception as e:
        # Deliberately swallowed and SAID. A recorder that takes the guard down
        # is worse than one that misses a sample, but a recorder that fails
        # quietly leaves the same empty file as one that was never called.
        print(f"  !! could not append history: {e}")


def probe():
    """Report exactly what this process can and cannot do under launchd.

    Run once from a real LaunchAgent and read the log. Nothing in this file may
    depend on a capability that has not appeared in a probe run -- the whole
    class of bug this guards against is a monitor that assumes access it does
    not have and reports green forever.
    """
    print(f"probe {time.strftime('%Y-%m-%dT%H:%M:%S')}  euid={os.geteuid()}")
    print(f"  state dir writable: {os.access(STATE_DIR, os.W_OK)} ({STATE_DIR})")
    for name in ("vm.swapusage", "kern.memorystatus_level", "vm.loadavg", "hw.ncpu"):
        print(f"  sysctl {name}: {str(sysctl(name))[:70]!r}")
    out, rc = sh("/bin/ps -axo pid= | /usr/bin/wc -l")
    print(f"  ps: rc={rc} procs={out}")
    print(f"  tmux binary present: {os.path.exists(TMUX)}")
    out, rc = sh(f"{tmux()} ls")
    print(f"  tmux ls: rc={rc} out={out[:200]!r}")
    if CHECKOUTS_DIR:
        out, rc = sh(f"/bin/ls {shlex.quote(CHECKOUTS_DIR)} >/dev/null")
        print(f"  secondary volume readable (expected NO): rc={rc}")
    else:
        print(f"  secondary volume NOT CHECKED: the checkout's path could not "
              f"be read: {REPO_ROOT_ERROR} {REPO_ROOT_FIX}")
    print(f"  notify path: {notify('fleet guard', 'probe run -- ignore')}")


def main():
    if "--probe" in sys.argv:
        probe()
        return 0
    if "--selftest" in sys.argv:
        return selftest(cold="--cold" in sys.argv)
    if "--chrome-list" in sys.argv:
        reap_orphaned_chromes(dry_run=True, log=print)
        return 0
    if "--chrome-reap" in sys.argv:
        reap_orphaned_chromes(dry_run=False, log=print)
        return 0
    if "--agent-list" in sys.argv:
        # Memory only: a CPU verdict needs the CPU time from an earlier run,
        # and this one-off pass reads none.
        s = reap_agent_runaways({}, time.time(), dry_run=True, log=print)
        print(f"AGENT-REAP {agent_reap_text(s)} (dry run; CPU not judged)")
        return 0

    m = read_metrics()
    now = time.time()
    state, problem = sanitize_state(load_state())
    if problem:
        print(f"  !! {problem}")

    # Trend and cause, from history and one process-table read. "unknown" is a
    # state of its own and is printed, never folded into ok.
    trend = swap_trend(read_history(), m["swap_gb"], now)
    rows = read_process_table()
    me = getpass.getuser()
    runaways = find_runaway_renderers(rows)
    chrome = chrome_cause(rows, me)

    def judge(st):
        pg = paging_rate(st.get("metrics"), m, st.get("pagein_high_runs", 0))
        return pg, assess(st, m, trend, pg, chrome, runaways, now,
                          causes_known=rows is not None)
    try:
        paging, verdict = judge(state)
    except Exception as e:
        # Whatever sanitize_state did not foresee. Everything below (loop
        # revival, the orphan reap, save_state) must still run, and the state
        # saved at the end replaces the one that raised.
        print(f"  !! state unusable ({type(e).__name__}: {e}) -- starting "
              f"from empty state")
        state = {}
        paging, verdict = judge(state)
    worst, bands, reason = verdict["worst"], verdict["bands"], verdict["reason"]
    loops = loop_status()
    revived = {}
    for name, status in list(loops.items()):
        if status == "down":
            ok, detail = revive(name, LOOPS[name])
            revived[name] = detail
            loops[name] = "revived" if ok else "revive-failed"
    down = [n for n, s in loops.items() if s not in ("up", "revived", "no-config")]
    not_checked = [n for n, s in loops.items() if s == "no-config"]

    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    # The whole reason a restart failed. The banner has no room for it.
    for name in revived:
        if loops[name] == "revive-failed":
            print(f"[{stamp}] LOOP NOT RESTARTED {name}: {revived[name]}")
    detail = (f"swap {m['swap_gb']}GB ({trend['text']}) · {paging['text']} · "
              f"anon+comp {m['anon_gb']}/"
              f"{m['compressed_gb']}GB · free {m['free_pct']}% · "
              f"boot disk {m['boot_free_gb']}GB free · "
              f"load {m['load_per_core']}/core · orphan workers "
              f"{m['orphan_workers']} ({m['orphan_worker_gb']}GB) · "
              f"{m['claude_sessions']} sessions ({m['claude_gb']}GB rss) · "
              f"healthcheck {m['healthcheck_age_min']}m old")
    if rows is None:
        detail += " · process table UNREADABLE (cause unknown)"
    print(f"[{stamp}] {worst.upper()} {detail} · loops {loops}")

    # Every cycle, independent of the swap/memory band: reap any headless
    # Chrome left behind by a killed agent run. Silent when there is nothing
    # to reap (matches the guard's own "silent unless something changed"
    # design); loud when `ps` itself could not be read.
    reap_orphaned_chromes(dry_run=False, log=lambda msg: print(f"[{stamp}] {msg}"))

    # The attribution line. Only on a bad band, and written BEFORE any notify
    # so it survives a machine that wedges before the next run.
    holders = ""
    causes = describe_cause(chrome, runaways)
    if worst in ("warn", "critical"):
        holders = top_holders()
        print(f"[{stamp}] HOLDERS {holders}")
        for c in causes:
            print(f"[{stamp}] CAUSE {c}")
        sys.stdout.flush()

    prev_down = state.get("loops_down", [])
    last_notified = state.get("notified_at", 0)

    loops_newly_down = sorted(set(down) - set(prev_down))
    newly_not_checked = sorted(
        set(not_checked) - set(state.get("loops_not_checked") or []))

    fired = False
    if reason in ("escalated", "changed", "unchanged-resend"):
        worst, bad = alert_title(verdict)
        trendline = [t["text"] for t in (trend, paging) if t["band"] != "ok"]
        notify(f"Fleet guard: {worst}",
               " · ".join([bad] + trendline + causes) + f" — {detail}")
        # The banner is for the person at the machine; this is for the agent
        # that can act on it. Both, every time -- neither substitutes.
        delivery = hive_alert(f"{worst.upper()} — {bad}",
                              " · ".join(trendline + causes)
                              + f" · {detail} · HOLDERS {holders}")
        print(f"[{stamp}] HIVE-ALERT {delivery}")
        sys.stdout.flush()
        state["hive_alert"] = delivery
        fired = True
    elif reason == "recovered":
        notify("Fleet guard: recovered", detail)
        fired = True
    if revived:
        ok = [n for n in revived if loops[n] == "revived"]
        if ok:
            notify("Monitor loop restarted", f"{', '.join(ok)} was down, back up")
            fired = True
    if loops_newly_down:
        notify("Monitor loop down", loop_down_banner(loops_newly_down, revived))
        fired = True
    if newly_not_checked:
        notify("Monitor loop not checked",
               f"{', '.join(newly_not_checked)}: its address could not be read, "
               f"so it was neither probed nor restarted. Rerun "
               f"scripts/install_healthcheck.py")
        fired = True

    # Every cycle too: stop a runaway agent-started process (see
    # reap_agent_runaways). After the band alert, so a slow footprint read or
    # a 10s SIGTERM grace cannot hold that alert up; before save_state, so
    # the CPU samples it needs next run are kept. A raise here must not stop
    # the run, and it is said in the run line, never read as "nothing found".
    try:
        agent = reap_agent_runaways(state.get("agent_cpu") or {}, time.time(),
                                    log=lambda msg: print(f"[{stamp}] {msg}"))
    except Exception as e:
        print(f"[{stamp}] AGENT-REAP failed: {type(e).__name__}: {e}")
        agent = None
    print(f"[{stamp}] AGENT-REAP {agent_reap_text(agent)}")
    agent_title, agent_msg, agent_failed = agent_reap_alert(
        agent, state.get("agent_reap_failed"), now)
    if agent_title:
        delivery = hive_alert(agent_title, agent_msg)
        print(f"[{stamp}] HIVE-ALERT agent-reap {delivery}")
    sys.stdout.flush()

    snapshot = {
        "band": verdict["worst"],
        "bands": bands,
        "metrics": m,
        "holders": holders,
        "loops": loops,
        "loops_down": down,
        "loops_not_checked": not_checked,
        "revived": revived,
        "checked_at": stamp,
        "notified_at": now if fired else last_notified,
        # The last run's CPU times: kept even when ps was unreadable this
        # run, so one bad read does not restart every "sustained" clock.
        "agent_cpu": (agent or {}).get("samples") or state.get("agent_cpu") or {},
        "agent_reap_failed": agent_failed,
        "agent_reap": agent_reap_text(agent),
    }
    snapshot.update(verdict["memory"])
    save_state(snapshot)
    record_history(snapshot)

    # The disk half of the Chrome leak, at most once a day. Last, so that a slow
    # lsof or a big backlog cannot hold up the alert or the saved state.
    sys.stdout.flush()
    try:
        sweep_chrome_profiles(log=lambda msg: print(f"[{stamp}] {msg}"))
    except Exception as e:
        print(f"[{stamp}] CHROME-SWEEP failed: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
