#!/usr/bin/env python3
"""
Respawn Bryan's long-running Claude Code sessions in detached tmux sessions.

Reads `registry.yaml` from the parent ai-team-lead repo. For each
project with `respawn: true`, depending on --mode:
  - `missing` (default): spawn only if no claude is running with that cwd.
  - `plugin`: kill + respawn any session that does not have the
    canonical fleet plugin loaded, under either install key
    (`claude-workspaces@claude-workspaces` or the pre-rename
    `live-feedback@claude-live-feedback`).
  - `all`: kill + respawn every respawn=true session (skipping the team-lead's
    own claude — never kill self).
  - `running`: kill + respawn every session that is ACTUALLY running, at the
    path holding its transcript, ignoring the registry entirely. This is the
    account-switch mode — after a /login, a session keeps the old account's
    MCP connections, RC registration, and startup env until it restarts.

Launches via tmux (`zsh -ic 'claude --resume <id>'`, where <id> is the newest
conversation that started in that project; see own_conversation). The interactive zsh shell
sources ~/.zshrc, where the `claude` shell function injects the canonical
channel + dev-plugin flags. Bare /Users/.../bin/claude does NOT get those
flags.

When --execute is passed and any sessions are spawned, the script also (by
default):
  - Polls each new tmux pane for known startup dialogs (resume-from-summary,
    dev-channel approval, MCP-server approval, generic "Enter to confirm")
    and sends Enter to dismiss them — the safe default in every dialog we
    ship is "yes/accept".
  - Sweeps orphaned `claude-hive-mcp/server.ts` processes (re-parented to
    PID 1) left behind by killed claudes — without this, new sessions can't
    register with claude-hive cleanly.

Pass --no-auto-accept to skip the post-spawn dialog acceptance + cleanup.

Pass --fresh to spawn every session with EMPTY context (no --resume). The
previous conversation is not lost -- it stays on disk and is resumable with
/resume. For per-agent behaviour set `fresh_start: true` on a registry entry
instead; that is how an assistant clears at task boundaries while a builder
keeps its history. There is no agent-callable /clear, so this is the only
mechanical way to clear a session.

Safety: this script is **dry-run by default**. Pass `--execute` to actually
do anything destructive (kill/spawn/sweep). Without `--execute` it just
prints what it WOULD do.

No PyYAML dependency — uses a minimal regex-based parser that handles the
registry's specific structure (2-space project keys, 4-space scalar fields).
Ignores nested blocks like `docs:`, `linear:`, `notion:` etc.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple, NamedTuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.normpath(os.path.join(SCRIPT_DIR, "..", "..", ".."))
REGISTRY_PATH = os.path.join(REPO_ROOT, "registry.yaml")
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
import local_config  # noqa: E402
LSOF_TIMEOUT_SEC = 5.0
PS_TIMEOUT_SEC = 5.0

# Marker substrings in claude argv indicating the canonical fleet plugin is
# loaded. Used by --mode=plugin to detect sessions that need an upgrade.
#
# BOTH spellings are accepted, and this is load-bearing during the
# live-feedback -> claude-workspaces rename (2026-08-18). A session emits the
# new install key only after it restarts onto the new bundle, so the two
# coexist across the fleet for the whole transition. Matching only one spelling
# would make --mode=plugin classify every session on the other side of the
# rollout as "missing the plugin" and kill+respawn the entire fleet -- the most
# expensive possible false positive, since the fix looks exactly like the work.
PLUGIN_MARKERS = (
    "plugin:claude-workspaces@claude-workspaces",
    "plugin:live-feedback@claude-live-feedback",
)


def has_fleet_plugin(argv: str) -> bool:
    """True if argv carries the fleet plugin under EITHER name."""
    return any(m in argv for m in PLUGIN_MARKERS)

TMUX_BIN = "/opt/homebrew/bin/tmux"

# This machine's own launch details: where a peer's Discord state lives, what
# an empty one holds, and the flag that loads a direct channel server. They are
# not written in this file. They are read from the `local:` block of
# registry.yaml (scripts/local_config.py; registry.yaml.example lists the keys).
LOCAL_KEYS = (
    "discord_state_subdir",
    "discord_allowlist_file",
    "discord_empty_allowlist",
    "no_discord_state_dir",
    "dev_channel_flag",
    "session_tmp_dir",
)
_LOCAL_VALUES: Optional[Dict[str, str]] = None


def local_values() -> Dict[str, str]:
    """The launch details above, read once. Exits, naming what could not be
    read, when the block or a key is missing.

    main() calls this before it kills or spawns anything: a respawn that found
    the values missing halfway through would leave the fleet down, and one that
    guessed them would start peers on the wrong Discord state.
    """
    global _LOCAL_VALUES
    if _LOCAL_VALUES is None:
        try:
            found = local_config.require(*LOCAL_KEYS)
        except local_config.LocalConfigError as e:
            sys.exit(f"respawn.py: nothing killed, nothing spawned. {e}")
        _LOCAL_VALUES = dict(zip(LOCAL_KEYS, found))
    return _LOCAL_VALUES


# Per-peer DISCORD_STATE_DIR. Gotcha: if you don't scope this per-session, every
# peer claude inherits the spawner's DISCORD_STATE_DIR (via env propagation), so
# every peer reads the spawner's Discord state and subscribes to its channel.
#
# Encoded fix:
#   - A peer WITH Discord state of its own uses that.
#   - A peer WITHOUT any uses a shared state dir that holds an empty allowlist
#     and no token, so the plugin loads and nothing connects.
#   - Per-session env is passed via `tmux new-session -e VAR=VAL`, NOT via the
#     spawner's environment. Reason: tmux's `new-session` reuses the existing
#     tmux server's env if a server is already running; the client's env at
#     spawn time gets ignored. The `-e` flag overrides per-session.
def no_discord_state_dir() -> str:
    """The shared state dir for a peer with no Discord state of its own."""
    return os.path.expanduser(local_values()["no_discord_state_dir"])


def ensure_no_discord_state() -> None:
    """Create the shared empty Discord state dir if it doesn't exist. The empty
    allowlist + missing .env means the discord plugin loads but doesn't connect."""
    values = local_values()
    state_dir = no_discord_state_dir()
    os.makedirs(state_dir, exist_ok=True)
    allowlist = os.path.join(state_dir, values["discord_allowlist_file"])
    if not os.path.isfile(allowlist):
        with open(allowlist, "w") as f:
            f.write(values["discord_empty_allowlist"] + "\n")


def discord_state_dir_for(path: str) -> str:
    """Return the DISCORD_STATE_DIR a peer should use.

    - If the peer has Discord state of its own, use the peer's local state dir.
    - Otherwise, use the shared empty Discord state — the plugin loads but
      doesn't connect because there's no token + empty access.
    """
    values = local_values()
    local = os.path.join(os.path.realpath(path), values["discord_state_subdir"])
    if os.path.isfile(os.path.join(local, values["discord_allowlist_file"])):
        return local
    return no_discord_state_dir()


# Project-scoped MCP servers that stand in for a broken `plugin:` channel.
# Background (2026-08-09): every plugin-provided MCP server stopped connecting
# fleet-wide — Claude Code resolved them into the config and then never
# attempted the connection. The workaround is to register the same server as an
# ordinary MCP server (`claude mcp add <name> --scope local -- <same command>`),
# which uses the code path that still works. But the channel flag the `claude`
# shell function passes names the PLUGIN server, so the direct copy provides the
# tools and no inbound push: its messages stop waking the session. Declaring the
# direct server as a channel too is what restores the wake.
#
# Keyed off ~/.claude.json rather than hardcoded, so a peer gets the flag only
# if it actually has the direct registration.
#
# live-feedback was briefly on this list (2026-08-10) and has been removed. Its
# outage was NOT a plugin-path fault: the plugin shipped `"command": "node"`,
# and node comes from nvm, so it existed only in an interactive shell. Plugin
# 0.1.0 fixed that in the right place — a /bin/sh launcher committed in the
# plugin itself — and a cold session with node absent from PATH now connects the
# PLUGIN server in 244ms. Reaching for a direct registration was the wrong
# instinct: check that the server's own spawn command works from a
# non-interactive shell before concluding the plugin mechanism is at fault.
DIRECT_CHANNEL_SERVERS = ["plugin_discord_discord"]


def project_config_keys(path: str) -> List[str]:
    """The ~/.claude.json `projects` keys that could hold this cwd's config.

    Usually just the realpath. But for a GIT WORKTREE, Claude Code keys project
    config by the MAIN repo rather than the worktree — running `claude mcp add`
    from inside a worktree writes the entry under the repo that owns the git
    common dir. Measured 2026-08-10: looking up only the realpath silently found
    nothing and dropped the channel flag for every worktree session.
    """
    keys = [os.path.realpath(path)]
    common = subprocess.run(["git", "-C", path, "rev-parse", "--git-common-dir"],
                            capture_output=True, text=True)
    if common.returncode == 0:
        main_repo = os.path.dirname(os.path.realpath(
            os.path.join(path, common.stdout.strip())))
        if main_repo not in keys:
            keys.append(main_repo)
    return keys


# Config folder of a second subscription account, set by --account-dir. None
# means the default folder (~/.claude with ~/.claude.json beside it).
ACCOUNT_DIR: Optional[str] = None

# Model for every spawned session, set by --model. None leaves the choice to
# settings, but a resumed conversation can keep an older model from its own
# history, so a restart alone does not move it.
MODEL: Optional[str] = None
# --resume-id <uuid>: resume this exact conversation instead of the one
# own_conversation() picks. One --at only.
RESUME_ID: Optional[str] = None

# Lead name in the lead-sandbox config, set by --sandbox. When set, the spawned
# claude runs inside claude-workspaces' lead sandbox, which walls the session
# off from other projects' folders. None spawns without it, as before.
SANDBOX_LEAD: Optional[str] = None
SANDBOX_SCRIPT = '"$HOME/Library/Application Support/claude-workspaces/repo/scripts/lead-sandbox.ts"'
SANDBOX_CONFIG = "~/.config/claude-workspaces/lead-sandbox.json"


def global_config_path() -> str:
    """The `.claude.json` a spawned session will read. Under CLAUDE_CONFIG_DIR
    Claude Code keeps it inside the folder, not in $HOME."""
    if ACCOUNT_DIR:
        return os.path.join(ACCOUNT_DIR, ".claude.json")
    return os.path.expanduser("~/.claude.json")


def resolve_account_dir(raw: str) -> Tuple[str, Optional[str]]:
    """Canonicalize an --account-dir value and check it is usable.

    Returns (path, problem). The path is the realpath because the Keychain
    entry holding the folder's login is keyed to the exact path string: the
    /login run and every spawn must spell it the same way, and the realpath is
    the one spelling both can agree on. `problem` is None when the folder is
    ready, else why it is not.
    """
    path = os.path.realpath(os.path.expanduser(raw))
    cfg = os.path.join(path, ".claude.json")
    if not os.path.isdir(path):
        return path, "folder does not exist (build it with scripts/account_dir.py)"
    if os.path.islink(cfg):
        return path, ".claude.json is a link; it must be the folder's own file"
    try:
        with open(cfg) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return path, ".claude.json is missing or unreadable (build it with scripts/account_dir.py)"
    if not data.get("oauthAccount"):
        return path, ("no login recorded yet; run "
                      f"`CLAUDE_CONFIG_DIR={path} claude` and /login first")
    return path, None


def direct_channel_flags(path: str) -> str:
    """Return a `<channel flag> server:<name>` pair for each of the
    DIRECT_CHANNEL_SERVERS registered project-scoped for this path. The flag
    itself is the `dev_channel_flag` local value."""
    try:
        with open(global_config_path()) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return ""
    projects = cfg.get("projects") or {}
    registered = {}
    for key in project_config_keys(path):
        registered.update((projects.get(key) or {}).get("mcpServers") or {})
    wanted = [name for name in DIRECT_CHANNEL_SERVERS if name in registered]
    if not wanted:
        return ""
    flag = local_values()["dev_channel_flag"]
    return "".join(f" {flag} server:{name}" for name in wanted)

# Substrings that identify known interactive startup dialogs. If any of these
# appear in a session's captured pane, we send Enter to accept the default
# (which is always the safe option: "resume from summary", "approve channel",
# "trust workspace"). Pattern list intentionally narrow — false positives
# would send unwanted Enters into an interactive session.
DIALOG_PATTERNS = [
    "Resume from summary",                    # auto-compact-on-resume dialog
    "Resume full session as-is",              # same dialog (different line)
    "I am using this for local development",  # dev-channel approval
    "Use this and all future MCP servers",    # MCP-server approval dialog
    "Yes, I trust this folder",               # folder-trust dialog — DEFAULT IS "No, exit", answered Down+Enter
    "Enter to confirm",                       # generic confirm dialog footer (catches any dialog with this footer)
]

# The resume dialog specifically. Its DEFAULT option is "Resume from summary",
# i.e. a bare Enter COMPACTS the session. Under --no-compact we arrow down one
# and take "Resume full session as-is" instead, preserving full context.
RESUME_DIALOG_PATTERNS = [
    "Resume from summary",
    "Resume full session as-is",
]

# The folder-trust dialog, shown the first time claude runs in a directory it
# has not seen. Its DEFAULT is "No, exit" — so the bare Enter that dismisses
# every other startup dialog SELECTS EXIT and the session dies silently. The
# spawn reports success, tmux reports the session created, and there is no
# session a moment later.
#
# Found 2026-09-04 scaffolding a new project: `--mode missing --only <new>`
# printed "spawned tmux:<name>" three times and produced nothing, because a
# brand-new repo is exactly the case where this dialog appears and nothing
# else in the fleet ever hits it. Answer it Down+Enter, like the resume
# dialog, and never widen the bare-Enter default to cover a dialog without
# reading which option it lands on.
TRUST_DIALOG_PATTERNS = [
    "Is this a project you created or one you trust",
    "Yes, I trust this folder",
]

# The account-mismatch dialog, shown when a resumed session was started under a
# different login than the current one. Its DEFAULT is "Exit Claude Code", so a
# bare Enter kills the session. Found 2026-12-17: after an account switch, ten
# resumed peers sat at this dialog for three hours because nothing answered it.
# Answer it by selecting "Continue, and don't ask again ...", then "Continue" on
# the confirm screen, whose default is "Go Back". Each Enter is sent only after
# the highlighted line is read back and matches.
ACCOUNT_DIALOG_PATTERNS = [
    "This session belongs to another account",
]
ACCOUNT_CHOICE = "Continue, and don't ask again"
ACCOUNT_FIRST_MARKER = "Exit Claude Code"
ACCOUNT_CONFIRM_MARKER = "Go Back"
ACCOUNT_CONFIRM_CHOICE = "Continue"
KEY_SETTLE_SEC = 0.3
DIALOG_POLL_INTERVAL_SEC = 3.0
DIALOG_POLL_MAX_ITER = 25  # ~75s of polling — zsh -ic boot is slower than direct binary, dialogs can take 30-50s to appear

# Seconds to wait between spawns.
#
# WHY THIS EXISTS (2026-07-13): spawning the whole fleet at once made every session
# race to start its plugin MCP servers simultaneously. Some handshakes lost the race,
# Claude gave up on those servers, and their tools were never registered — leaving an
# MCP child process alive but orphaned and idle. The peer looked healthy from the
# outside and had silently lost a channel (one peer lost Discord; two peers lost
# live-feedback). Nobody noticed for days, because "the process is running" was the
# only thing anyone checked.
#
# Staggering is cheap insurance. Do not set this to 0 to "speed up" a fleet respawn.
SPAWN_STAGGER_SEC = 8.0
# Discord-bearing sessions start last and slower — see the spawn loop.
DISCORD_STAGGER_SEC = 25.0

# Plugin MCP servers we expect a healthy session to have spoken to. Used by the
# post-spawn health check, which is advisory: it reports, it does not fail the run.
EXPECTED_MCP_MARKERS = {
    "claude-hive": "claude-hive-mcp",
    # Matches either checkout dir name across the rename: the repo is
    # claude-workspaces-plugin, the older local clone is
    # claude-live-feedback-plugin. The tail is identical in both.
    "workspaces": "-plugin/packages/plugin/mcp",
    "discord": "claude-plugins-official/discord",
}


# --- registry.yaml parsing ---------------------------------------------------

def parse_registry(path: str) -> Dict[str, Dict[str, str]]:
    if not os.path.isfile(path):
        sys.exit(f"registry.yaml not found at {path}")
    projects: Dict[str, Dict[str, str]] = {}
    current: Optional[str] = None
    with open(path, "r") as f:
        for raw in f:
            line = raw.rstrip("\n")
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = re.match(r"^  ([a-zA-Z][a-zA-Z0-9_-]*):\s*$", line)
            if m:
                current = m.group(1)
                projects[current] = {}
                continue
            if current is None:
                continue
            m = re.match(r"^    ([a-z_]+):\s*(.*)$", line)
            if m:
                key = m.group(1)
                value = m.group(2)
                # Strip a trailing inline comment. Without this, a value written
                # `respawn: true   # why` parses as "true   # why" and every
                # equality test against it silently fails -- the project vanishes
                # from the target list, which reads exactly like "already running".
                # Cost one silent no-op on 2026-09-16; hive_stable_id had been
                # carrying its comment into the parsed value the whole time.
                value = re.split(r"\s+#", value, maxsplit=1)[0]
                value = value.strip().strip('"').strip("'")
                if value:
                    projects[current][key] = value
    return projects


def humanize(name: str) -> str:
    return name.replace("-", " ").replace("_", " ").title()


# --- fresh-start (clear-on-respawn) ------------------------------------------
#
# There is NO agent-callable /clear or /compact. Verified against the 2.1.229
# binary: both are `type:"local"` commands dispatched from the input line, and
# every programmatic route into a session's queue (hive/peer, MCP channel, the
# report path, /loop wake-ups, cron fires) is enqueued with
# `skipSlashCommands: true` -- the text arrives as literal characters. So a
# session cannot clear itself and cannot be told to, by anyone.
#
# Respawning WITHOUT --resume is therefore the only mechanical clear we have.
# It is not destructive: the previous conversation stays on disk and is
# resumable with /resume. What it costs is the session's working context, so
# this is right for assistants that should start each task clean and wrong for
# a builder mid-goal -- use --exclude for anything in flight.
FORCE_FRESH = False


def fresh_start_paths() -> set:
    """Realpaths of registry projects marked `fresh_start: true`.

    Per-agent rather than global, because the whole point is that assistants
    clear at task boundaries while builders keep their history. A project with
    no `fresh_start` field resumes its conversation as usual.
    """
    out = set()
    for fields in parse_registry(REGISTRY_PATH).values():
        # The registry parser does not strip inline comments, so a field
        # written `fresh_start: true   # why` arrives with the comment still
        # attached. Compare on the first token, never on the whole value.
        if fields.get("fresh_start", "").split("#")[0].strip().lower() != "true":
            continue
        raw = fields.get("path", "")
        if raw:
            out.add(os.path.realpath(os.path.expanduser(raw)))
    return out


def wants_fresh(path: str) -> bool:
    """True if this session should come back with empty context."""
    if FORCE_FRESH:
        return True
    return os.path.realpath(path) in fresh_start_paths()


def collect_targets(named: bool = False) -> List[Tuple[str, str]]:
    """Return list of (session_name, expanded_path) for registry projects.

    `respawn: true` gates BULK behaviour -- "act on the fleet" must not sweep up
    a project nobody asked about. It was never meant to gate a project the
    caller named. With `named=True` (i.e. `--only` was passed) every registry
    entry is a candidate, because the caller has already done the selecting.

    Without this, the ephemeral-agent lifecycle had no route at all: a
    task-driven peer is exactly the kind that sits `respawn: false`, so
    `--mode missing --only <it>` aborted with "matched none of the targets"
    while `--mode running` saw nothing to restart. The gap pushed the caller
    toward a hand-rolled `tmux new-session`, which silently drops the board
    identity, the per-peer DISCORD_STATE_DIR, the dialog dismissal and the
    orphan-MCP sweep -- and comes up looking healthy until its first write.
    """
    projects = parse_registry(REGISTRY_PATH)
    targets: List[Tuple[str, str]] = []
    for name, fields in projects.items():
        if not named and fields.get("respawn", "").lower() != "true":
            continue
        raw_path = fields.get("path", "")
        if not raw_path:
            print(f"[skip] {name}: no path field", file=sys.stderr)
            continue
        path = os.path.expanduser(raw_path)
        if not os.path.isdir(path):
            print(f"[skip] {name}: path missing on disk: {path}", file=sys.stderr)
            continue
        session_name = fields.get("session_name", "") or humanize(name)
        targets.append((session_name, path))
    return targets


# --- claude process discovery ------------------------------------------------

def get_running_claude_processes() -> Dict[int, Dict[str, str]]:
    """Return {pid: {"cwd": str, "argv": str}} for each top-level claude
    process currently running. Filters strictly to processes whose first
    argv element basename is exactly `claude`.
    """
    out: Dict[int, Dict[str, str]] = {}
    try:
        ps_out = subprocess.run(
            ["ps", "-axww", "-o", "pid=,command="],
            capture_output=True, text=True, timeout=PS_TIMEOUT_SEC,
        ).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return out

    pids: List[Tuple[int, str]] = []
    for line in ps_out.split("\n"):
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(\d+)\s+(.+)$", line)
        if not m:
            continue
        pid, cmd = int(m.group(1)), m.group(2).strip()
        if not cmd:
            continue
        first_arg = cmd.split()[0]
        if os.path.basename(first_arg) == "claude":
            pids.append((pid, cmd))

    if not pids:
        return out

    try:
        result = subprocess.run(
            ["lsof", "-a", "-p", ",".join(str(p[0]) for p in pids), "-d", "cwd", "-Fpn"],
            capture_output=True, text=True, timeout=LSOF_TIMEOUT_SEC,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return out

    pid_to_cwd: Dict[int, str] = {}
    cur_pid: Optional[int] = None
    for ln in result.stdout.split("\n"):
        if ln.startswith("p") and len(ln) > 1:
            try:
                cur_pid = int(ln[1:])
            except ValueError:
                cur_pid = None
        elif ln.startswith("n") and len(ln) > 1 and cur_pid is not None:
            cwd = ln[1:].strip()
            if cwd:
                try:
                    pid_to_cwd[cur_pid] = os.path.realpath(cwd)
                except Exception:
                    pid_to_cwd[cur_pid] = cwd

    for pid, cmd in pids:
        out[pid] = {"cwd": pid_to_cwd.get(pid, ""), "argv": cmd}
    return out


def _tmux_session_for_pids() -> Dict[int, str]:
    """Map every pid living under a tmux pane -> that pane's session name.

    Walks each claude's parent chain rather than matching pane_pid directly,
    because the pane's own process is the `zsh -ic` wrapper, not claude.
    """
    r = subprocess.run([TMUX_BIN, "list-panes", "-a", "-F", "#{session_name}|#{pane_pid}"],
                       capture_output=True, text=True, timeout=3.0)
    pane_owner: Dict[int, str] = {}
    for ln in r.stdout.splitlines():
        if "|" in ln:
            sess, pid = ln.rsplit("|", 1)
            try:
                pane_owner[int(pid)] = sess
            except ValueError:
                pass
    return pane_owner


def _ancestor_tmux_session(pid: int, pane_owner: Dict[int, str]) -> Optional[str]:
    cur = pid
    for _ in range(8):
        if cur in pane_owner:
            return pane_owner[cur]
        try:
            r = subprocess.run(["ps", "-p", str(cur), "-o", "ppid="],
                               capture_output=True, text=True, timeout=2.0)
            cur = int(r.stdout.strip() or "0")
        except Exception:
            return None
        if cur <= 1:
            return None
    return None


def resolve_home_path(cwd: str) -> str:
    """Return the path a session must be respawned from to resume its own history.

    Claude Code keys transcripts on the cwd it was launched from, and a worktree
    session does NOT reliably get its own key: one project's worktree session
    stores its transcript under the MAIN repo's encoding, while another's
    stores it under the worktree's. Respawning at the wrong one makes
    it find nothing and silently start a BRAND NEW session — the
    running one's entire context, gone with no error.

    So don't guess from the shape of the path: walk up from the cwd and respawn
    at the first ancestor that holds a conversation resume_flag would resume.
    """
    p = os.path.realpath(cwd)
    stop = os.path.realpath(os.path.expanduser("~/dev"))
    while True:
        if own_conversation(p):
            return p
        parent = os.path.dirname(p)
        if parent == p or p == stop or not p.startswith(stop):
            return os.path.realpath(cwd)
        p = parent


_REGISTRY_PATHS_CACHE: Optional[List[str]] = None


def registry_home_for(path: str) -> Optional[str]:
    """Return the registry path of the project that CONTAINS `path`, if any.

    A peer's home is its registry path; a worktree is temporary scratch. Nothing
    else in this script enforces that, and `resolve_home_path` above cannot: it
    is defined to find where the transcript LIVES, so if a session relocated its
    own transcript into a worktree, the walk stops there on the first iteration
    and faithfully returns the worktree. Both behaviours are correct in
    isolation and the outcome — a peer staying at its registered home — was
    owned by no step, so a misplacement got copied forward on every respawn.
    Measured 2026-08-17: a peer had lived in a doubly-nested worktree since
    09:20 and the account-switch respawn reproduced it exactly.

    This does the ownership half. It deliberately does NOT relocate anything:
    moving a transcript is how the misplacement happened in the first place, and
    respawning at a path whose transcript is elsewhere silently starts a blank
    session. It reports, and a human decides.

    Matches every registry project, not just `respawn: true` ones — a peer with
    `respawn: false` is exactly the kind that gets cycled by `--mode running`.
    """
    global _REGISTRY_PATHS_CACHE
    if _REGISTRY_PATHS_CACHE is None:
        paths = []
        for fields in parse_registry(REGISTRY_PATH).values():
            raw = fields.get("path", "")
            if not raw:
                continue
            p = os.path.realpath(os.path.expanduser(raw))
            if os.path.isdir(p):
                paths.append(p)
        # Longest first so a nested project wins over its parent.
        _REGISTRY_PATHS_CACHE = sorted(paths, key=len, reverse=True)
    real = os.path.realpath(path)
    for project in _REGISTRY_PATHS_CACHE:
        if real == project or real.startswith(project + os.sep):
            return project
    return None


_REGISTRY_NAMES_CACHE: Optional[List[Tuple[str, str]]] = None
_REGISTRY_WS_CACHE: Optional[List[Tuple[str, str]]] = None


def registry_session_name_for(path: str) -> Optional[str]:
    """The board identity the registry assigns to the project owning `path`.

    `session_name` IS the board identity -- every other mode passes it straight
    through as CW_AGENT_NAME. `--mode running` instead derived a name from the
    live process, down a chain ending at humanize(basename(cwd)), which agrees
    with the registry only when the directory happens to be named after the
    agent. Where they disagree the registry is right by definition:
    `claude-live-feedback-plugin` is the repo, `Workspaces` is the agent.

    Three things must line up to hit this, which is why it stayed hidden: a
    session spawned OUTSIDE this script (so no `-n`, no identity var, and no
    resolvable tmux ancestor -- the whole chain falls through) AND a directory
    name that differs from the agent name. Measured 2026-09-02: such a session
    came back as "Claude Live Feedback Plugin" and every board write it made
    was rejected as a shared identity.

    Ranked ABOVE argv's `-n` deliberately. `-n` is just the display name some
    earlier spawn used, so a wrong name propagates through every subsequent
    respawn -- the registry is the only source that can break that loop.

    Returns None for a path no registry project owns (a worktree under an
    unregistered repo, a project the registry never got), leaving the old
    chain to run for those.
    """
    global _REGISTRY_NAMES_CACHE
    if _REGISTRY_NAMES_CACHE is None:
        pairs: List[Tuple[str, str]] = []
        for name, fields in parse_registry(REGISTRY_PATH).items():
            raw = fields.get("path", "")
            if not raw:
                continue
            p = os.path.realpath(os.path.expanduser(raw))
            if os.path.isdir(p):
                pairs.append((p, fields.get("session_name", "") or humanize(name)))
        # Longest first so a nested project wins over its parent.
        _REGISTRY_NAMES_CACHE = sorted(pairs, key=lambda t: len(t[0]), reverse=True)
    real = os.path.realpath(path)
    for project, session_name in _REGISTRY_NAMES_CACHE:
        if real == project or real.startswith(project + os.sep):
            return session_name
    return None


def registry_workspace_id_for(path: str) -> Optional[str]:
    """The board id (`w-…`) the registry assigns to the project owning `path`.

    claude-workspaces 0.1.182 moved the end-of-turn note route under the board
    and made the Stop / PermissionDenied hooks read that board from the launch
    env. `readWorkspaceId` consults CW_WORKSPACE_ID then FEEDBACK_WORKSPACE_ID
    and has NO other fallback -- so a session spawned without it posts no turn
    notes at all. That failure is silent by design (every hook path exits 0),
    and the symptom is a peer whose Activity tab simply goes quiet, which is
    indistinguishable from a peer that did nothing.

    Path matching is prefix-based and longest-first, exactly as
    `registry_session_name_for` does it, so a session running out of a worktree
    resolves to its parent project's board rather than to nothing.

    Returns None when the registry entry carries no `workspace_id`. That is the
    pre-0.1.182 status quo -- no notes -- not a regression, so an unmapped
    project spawns normally instead of failing.
    """
    global _REGISTRY_WS_CACHE
    if _REGISTRY_WS_CACHE is None:
        pairs: List[Tuple[str, str]] = []
        for fields in parse_registry(REGISTRY_PATH).values():
            raw, wid = fields.get("path", ""), fields.get("workspace_id", "")
            if not raw or not wid:
                continue
            p = os.path.realpath(os.path.expanduser(raw))
            if os.path.isdir(p):
                pairs.append((p, wid))
        _REGISTRY_WS_CACHE = sorted(pairs, key=lambda t: len(t[0]), reverse=True)
    real = os.path.realpath(path)
    for project, wid in _REGISTRY_WS_CACHE:
        if real == project or real.startswith(project + os.sep):
            return wid
    return None


def registry_fields_for(path: str) -> Dict[str, str]:
    """The registry fields of the project owning `path`, longest path first,
    so a worktree session resolves to its parent project. Empty when no
    project owns the path."""
    best: Tuple[int, Dict[str, str]] = (-1, {})
    real = os.path.realpath(path)
    for fields in parse_registry(REGISTRY_PATH).values():
        raw = fields.get("path", "")
        if not raw:
            continue
        p = os.path.realpath(os.path.expanduser(raw))
        if (real == p or real.startswith(p + os.sep)) and len(p) > best[0]:
            best = (len(p), fields)
    return best[1]


def _security(args: List[str]) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(["security", *args], capture_output=True,
                              text=True, timeout=10.0)
    except (subprocess.TimeoutExpired, OSError):
        return None


def keychain_value(service: str) -> Optional[str]:
    """The password of the generic Keychain item `service`, or None when it is
    missing, locked, denied, or `security` hangs or cannot run."""
    r = _security(["find-generic-password", "-s", service, "-w"])
    value = r.stdout.strip() if r else ""
    return value if r and r.returncode == 0 and value else None


def keychain_item_exists(service: str) -> bool:
    """True when the generic Keychain item exists. Reads attributes only, so
    it never touches the secret and never raises an access prompt."""
    r = _security(["find-generic-password", "-s", service])
    return bool(r and r.returncode == 0)


class BoardEnvError(Exception):
    pass


_BOARD_ENV_CACHE: Dict[str, List[str]] = {}


BOARD_FIELDS = ("board_base_url", "board_access_secret_service",
                "board_access_client_id_item", "board_token_service")
# The plugin refuses a Keychain service name outside this set.
_KEYCHAIN_SERVICE_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def remote_board_env(path: str, session_name: Optional[str] = None) -> List[str]:
    """tmux `-e` args that point a peer at a board served from another host.

    A session launched without these keeps talking to the local server and
    loses its board the moment the board moves. Registry fields, all four or
    none:

      board_base_url: https://...            -> CW_BASE_URL + FEEDBACK_BASE_URL
      board_access_secret_service: <item>    -> CW_ACCESS_SECRET_SERVICE
      board_access_client_id_item: <item>    -> CW_ACCESS_CLIENT_ID, read from
                                                that Keychain item at spawn
      board_token_service: <item>            -> CW_BOARD_TOKEN_SERVICE, the
                                                Keychain item holding the
                                                agent's board token

    The board token belongs to one agent, the entry's `session_name`. A
    session under the same path with another name (a worktree builder) is
    refused rather than handed someone else's token.

    A peer with no board fields gets CW_BOARD_TOKEN_SERVICE set empty, so it
    cannot inherit another agent's token from the tmux server's environment.

    A partial set, a bad item name, or a Keychain item that cannot be read
    raises BoardEnvError: spawning with part of the values would bring the
    peer up looking healthy with no board tools.

    The result is cached per path and name. main() computes it before the kill
    phase and the spawn reuses it, so a Keychain read that fails the second
    time cannot leave a killed peer unspawned."""
    key = f"{os.path.realpath(path)}\0{session_name or ''}"
    if key in _BOARD_ENV_CACHE:
        return _BOARD_ENV_CACHE[key]
    fields = registry_fields_for(path)
    present = [k for k in BOARD_FIELDS if fields.get(k)]
    if not present:
        env = ["-e", "CW_BOARD_TOKEN_SERVICE="]
        _BOARD_ENV_CACHE[key] = env
        return env
    if len(present) != len(BOARD_FIELDS):
        missing = ", ".join(k for k in BOARD_FIELDS if k not in present)
        raise BoardEnvError(f"registry entry for {path} is missing {missing}")
    owner = fields.get("session_name")
    if session_name and owner and session_name != owner:
        raise BoardEnvError(
            f"{session_name} is not {owner}, the agent whose board token "
            f"{fields['board_token_service']} names")
    for k in ("board_access_secret_service", "board_access_client_id_item",
              "board_token_service"):
        if not _KEYCHAIN_SERVICE_RE.match(fields[k]):
            raise BoardEnvError(f"{k} {fields[k]!r} is not a valid Keychain service name")
    client_id = keychain_value(fields["board_access_client_id_item"])
    if not client_id:
        raise BoardEnvError(
            f"could not read Keychain item {fields['board_access_client_id_item']}")
    for k in ("board_access_secret_service", "board_token_service"):
        if not keychain_item_exists(fields[k]):
            raise BoardEnvError(f"no Keychain item {fields[k]}")
    url = fields["board_base_url"]
    # Both spellings: the plugin reads CW_BASE_URL first, so an inherited
    # CW_BASE_URL would otherwise point the peer back at the old server.
    env = ["-e", f"CW_BASE_URL={url}",
           "-e", f"FEEDBACK_BASE_URL={url}",
           "-e", f"CW_ACCESS_SECRET_SERVICE={fields['board_access_secret_service']}",
           "-e", f"CW_ACCESS_CLIENT_ID={client_id}",
           "-e", f"CW_BOARD_TOKEN_SERVICE={fields['board_token_service']}"]
    _BOARD_ENV_CACHE[key] = env
    return env


AGENT_NAME_VARS = ("CW_AGENT_NAME", "FEEDBACK_AGENT_NAME")


def agent_name_from_env(pid: int) -> Optional[str]:
    """The board identity this session is CURRENTLY running with.

    argv's `-n` is the name a session was LAUNCHED with, and a hand-rolled
    `tmux new-session ... claude --continue` has no `-n` at all. The fallbacks
    after it -- the ancestor tmux session name, then a humanized basename --
    are guesses derived from the path, and they are usually the wrong case
    ("workspaces", "clientorg-project-beta"). Respawning under a guessed name
    renames the peer on the board and orphans everything it wrote under its
    real one, with no error on either side.

    CW_AGENT_NAME is what claude-workspaces actually attributes writes to, so
    it is the authority whenever argv is silent. Read from the live process
    rather than from the registry: a worktree session's registry entry names
    the parent project, which is not who the board knows.
    """
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-wwwE"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    for var in AGENT_NAME_VARS:
        # Values contain spaces, so stop at the next VAR= rather than at
        # whitespace. Env in `ps -E` output is space-separated KEY=VALUE.
        m = re.search(r"\b%s=(.*?)(?=\s+[A-Za-z_][A-Za-z0-9_]*=|$)" % var, r.stdout)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def collect_running_targets(running: Dict[int, Dict[str, str]],
                            self_pid: Optional[int]) -> List[Tuple[str, str]]:
    """Return (display_name, cwd) for every live claude except the team-lead.

    Registry-independent by design. `--mode all` respawns what the registry
    SAYS should be up, at the registry's canonical path — which is what you
    want for a fleet reset. An account switch is the opposite problem: you need
    every session that is *actually* running to cycle, including ones with
    `respawn: false`, ones in a worktree, and ones the registry never got.
    Missing any of them leaves that peer bound to the old account's MCP
    handshakes and running on the previous session's env.

    Order puts a Discord-bearing session LAST so it starts alone, after the
    fleet has settled — its gateway handshake is the one that loses the
    startup race (2026-07-24).
    """
    pane_owner = _tmux_session_for_pids()
    targets: List[Tuple[str, str]] = []
    for pid, info in running.items():
        if self_pid is not None and pid == self_pid:
            continue
        # Other OS users' claude sessions are not ours to touch.
        if not info["argv"].startswith(os.path.expanduser("~/.local/bin/claude")):
            continue
        cwd = info["cwd"]
        if not cwd or not os.path.isdir(cwd):
            print(f"[skip] PID {pid}: cwd missing on disk ({cwd or '?'})", file=sys.stderr)
            continue
        # Stop at the next flag, not at end-of-line. `-n` is not necessarily the
        # last argument: spawn_session_tmux appends direct_channel_flags AFTER
        # it, so a greedy match swallowed them into the display name. That name
        # becomes the tmux session name, the -n display name, and
        # FEEDBACK_AGENT_NAME -- so the corrupted value meant the pre-existing
        # tmux session was NOT matched and killed, and the respawn produced a
        # SECOND session in the same cwd (two writers, colliding stable_ids)
        # with a garbage agent name and the channel flag applied twice.
        # Only sessions carrying a direct channel registration were affected,
        # which is why it survived: the dry run prints the name, and every
        # session that had ever been checked had -n last.
        m = re.search(r"\s-n\s+(.+?)(?=\s+--|$)", info["argv"])
        display = (
            registry_session_name_for(cwd)
            or (m.group(1).strip() if m else None)
            or agent_name_from_env(pid)
            or _ancestor_tmux_session(pid, pane_owner)
            or humanize(os.path.basename(cwd)))
        home = resolve_home_path(cwd)
        if home != cwd:
            print(f"[home] {display}: running in {cwd}\n"
                  f"       but its transcript lives under {home} — respawning there "
                  f"so its conversation is resumed.")
        registry_home = registry_home_for(home)
        if registry_home and registry_home != os.path.realpath(home):
            print(f"[misplaced] {display}: home is {home}\n"
                  f"            but its registry path is {registry_home}.\n"
                  f"            Respawning where it is, so it keeps its context —\n"
                  f"            but this session lives in a worktree and every respawn will\n"
                  f"            reproduce that until its transcript is migrated. See\n"
                  f"            'Misplaced session home' in the respawn-sessions SKILL.md.",
                  file=sys.stderr)
        targets.append((display, home))

    targets.sort(key=lambda t: discord_state_dir_for(t[1]) != no_discord_state_dir())
    return targets


def get_self_pid() -> Optional[int]:
    """Walk parent chain to find the team-lead's claude PID, so we never kill it."""
    pid = os.getppid()
    for _ in range(20):
        if pid <= 1:
            return None
        try:
            r = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                               capture_output=True, text=True, timeout=2.0)
            cmd = r.stdout.strip()
            if cmd and os.path.basename(cmd.split()[0]) == "claude":
                return pid
            r = subprocess.run(["ps", "-p", str(pid), "-o", "ppid="],
                               capture_output=True, text=True, timeout=2.0)
            pid = int(r.stdout.strip() or "0")
        except Exception:
            return None
    return None


# --- tmux spawning + interaction ---------------------------------------------

def transcript_dir_for(path: str) -> str:
    # Use realpath so a symlinked ~/dev (e.g., ~/dev -> /Volumes/Data/Users/...)
    # encodes to the same dir name Claude Code uses for transcripts when started
    # from a symlinked cwd. Without this, has_prior_session would miss every
    # session and we'd fall back to plain `claude` (no --resume).
    real = os.path.realpath(path)
    encoded = re.sub(r"[^A-Za-z0-9]", "-", real)
    return os.path.join(os.path.expanduser("~"), ".claude", "projects", encoded)


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def resume_id_problem(path: str, resume_id: str) -> Optional[str]:
    """Why --resume-id cannot be used at `path`, or None if it can.

    The transcript must live in THIS cwd's project dir. A conversation from
    another cwd is exactly the failure --resume-id exists to avoid."""
    if not _UUID_RE.match(resume_id):
        return f"{resume_id!r} is not a conversation id (expected a lowercase uuid)"
    transcript = os.path.join(transcript_dir_for(path), resume_id + ".jsonl")
    if not os.path.isfile(transcript):
        return f"no transcript {transcript} for {path}"
    # The project-dir name is lossy (every other character becomes -), so two
    # cwds can share it. Each transcript line records its real cwd; check that.
    try:
        facts = read_transcript_facts(transcript)
    except OSError as e:
        return f"cannot read {transcript}: {e}"
    if facts.start_cwd is None:
        return f"{transcript} records no cwd, so it cannot be matched to {path}"
    if not belongs_to(facts, path):
        return f"conversation {resume_id} ran in {facts.start_cwd}, not {os.path.realpath(path)}"
    return None


def project_root(path: str) -> str:
    """The main checkout that `path` belongs to: `path` minus a worktree part.

    A bare `worktrees/` folder counts only inside a git checkout. One that
    several projects share is not part of any of them."""
    real = os.path.realpath(path)
    root = real.split("/.claude/worktrees/")[0]
    outer, sep, _ = root.partition("/worktrees/")
    return outer if sep and os.path.exists(os.path.join(outer, ".git")) else root


def in_same_project(seen: str, path: str) -> bool:
    """True if `seen` is in the same project as `path`.

    A conversation can start in the main checkout and move to a worktree, start
    in a worktree and move back, or start in a subfolder. All are its own."""
    root = project_root(path)
    seen = os.path.realpath(seen)
    return seen == root or seen.startswith(root + "/")


def is_renamed_project(cwd: str) -> bool:
    """True if `cwd` is gone and was not just a folder inside a live checkout."""
    if os.path.exists(cwd):
        return False
    parent = os.path.dirname(cwd)
    while parent != os.path.dirname(parent):
        if os.path.exists(os.path.join(parent, ".git")):
            return False
        parent = os.path.dirname(parent)
    return True


class TranscriptFacts(NamedTuple):
    start_cwd: Optional[str]  # first cwd recorded
    last_cwd: Optional[str]   # last cwd recorded
    has_turn: bool            # holds at least one user or assistant line
    interactive: bool         # not purely one-shot `claude -p` runs


def belongs_to(facts: TranscriptFacts, path: str) -> bool:
    """True if the conversation began in `path`'s project, or began in a folder
    since renamed and was last used in `path`'s project."""
    if not facts.start_cwd:
        return False
    if in_same_project(facts.start_cwd, path):
        return True
    return is_renamed_project(facts.start_cwd) and in_same_project(facts.last_cwd, path)


# Transcripts reach several GB. The start says where a conversation began, and
# the end says whether a `claude -p` one was later continued by hand.
_SCAN_BYTES = 4_000_000


def read_transcript_facts(transcript: str) -> TranscriptFacts:
    """Facts from the first and last 4MB of a transcript. Raises OSError."""
    with open(transcript, "rb") as f:
        data = f.read(_SCAN_BYTES)
        size = os.fstat(f.fileno()).st_size
        if size > _SCAN_BYTES:
            f.seek(max(_SCAN_BYTES, size - _SCAN_BYTES))
            data += b"\n" + f.read(_SCAN_BYTES)
    start_cwd = last_cwd = None
    has_turn = False
    entrypoints = set()
    for line in data.split(b"\n"):
        try:
            entry = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        last_cwd = entry.get("cwd") or last_cwd
        start_cwd = start_cwd or last_cwd
        has_turn = has_turn or entry.get("type") in ("user", "assistant")
        if entry.get("entrypoint"):
            entrypoints.add(str(entry["entrypoint"]))
    interactive = not entrypoints or any(not e.startswith("sdk") for e in entrypoints)
    return TranscriptFacts(start_cwd, last_cwd, has_turn, interactive)


# path -> resume flag. main() fills it before the kill phase, so the choice it
# printed is the one used, and no transcript is read after a session is killed.
_RESUME_FLAGS: Dict[str, str] = {}


def resume_flag(path: str) -> str:
    """The resume part of the claude command line for a session at `path`."""
    if RESUME_ID:
        return f" --resume {shlex.quote(RESUME_ID)}"
    if path not in _RESUME_FLAGS:
        own = None if wants_fresh(path) else own_conversation(path)
        _RESUME_FLAGS[path] = f" --resume {shlex.quote(own)}" if own else ""
    return _RESUME_FLAGS[path]


def context_note(path: str) -> str:
    """What the operator is told about the context a spawn at `path` gets."""
    flag = resume_flag(path)
    if flag:
        return f"resumes {flag.split()[-1]}"
    if wants_fresh(path):
        return "empty context, as requested"
    if has_prior_session(path):
        return ("EMPTY CONTEXT: no resumable conversation of its own there. "
                "Use --at <path> --resume-id <uuid> to choose one")
    return "empty context, no history there"


def shared_conversations(to_spawn: List[Tuple[str, str]]) -> List[str]:
    """One line per conversation that two or more spawns would both resume."""
    names: Dict[str, List[str]] = {}
    for name, path in to_spawn:
        flag = resume_flag(path)
        if flag:
            names.setdefault(flag.split()[-1], []).append(name)
    return [f"{', '.join(n)} would all resume {conversation}"
            for conversation, n in names.items() if len(n) > 1]


def own_conversation(path: str) -> Optional[str]:
    """Id of the newest interactive conversation that began in `path`'s project.

    Never `--continue`: once a session has `cd`ed into this folder, --continue
    here can resume THAT session's conversation. Two live sessions then append
    to one transcript, and each reads the other project's history. Seen
    2026-09-14, 2026-11-04 and 2026-12-17.

    Skipped: one-shot `claude -p` runs and transcripts with no turns, which can
    be newer than the real conversation, and any file that cannot be read."""
    transcript_dir = transcript_dir_for(path)
    if not os.path.isdir(transcript_dir):
        return None
    found = []
    for entry in os.listdir(transcript_dir):
        stem, ext = os.path.splitext(entry)
        if ext != ".jsonl" or not _UUID_RE.match(stem):
            continue
        full = os.path.join(transcript_dir, entry)
        try:
            found.append((os.path.getmtime(full), stem, full))
        except OSError:
            continue
    for _, stem, full in sorted(found, reverse=True):
        try:
            facts = read_transcript_facts(full)
        except OSError:
            continue
        if facts.has_turn and facts.interactive and belongs_to(facts, path):
            return stem
    return None


def has_prior_session(path: str) -> bool:
    transcript_dir = transcript_dir_for(path)
    if not os.path.isdir(transcript_dir):
        return False
    for entry in os.listdir(transcript_dir):
        if entry.endswith(".jsonl"):
            return True
    return False


def to_tmux_session_name(display_name: str) -> str:
    """Convert 'My Project' -> 'my-project'. tmux session names should be
    shell-friendly: lowercase + spaces/underscores -> hyphens, drop leading/trailing -."""
    s = display_name.lower().replace(" ", "-").replace("_", "-")
    return s.strip("-")


def account_env() -> List[str]:
    """tmux `-e` args that put a spawn on the --account-dir login, if any."""
    return ["-e", f"CLAUDE_CONFIG_DIR={ACCOUNT_DIR}"] if ACCOUNT_DIR else []


def session_tmp_env() -> List[str]:
    """tmux `-e` args that put a session's scratch folder and command output
    under the `session_tmp_dir` local value, off the boot disk. Claude Code
    reads CLAUDE_CODE_TMPDIR at launch, so it has to be in the environment.

    Nothing for a sandboxed lead: the sandbox only knows the default folder, and
    a moved one would sit outside its rules. Raises OSError when the folder
    cannot be made; main() calls this before it kills anything."""
    if SANDBOX_LEAD:
        return []
    tmp_dir = os.path.expanduser(local_values()["session_tmp_dir"])
    os.makedirs(tmp_dir, mode=0o700, exist_ok=True)
    os.chmod(tmp_dir, 0o700)  # makedirs leaves the mode of an existing folder
    return ["-e", f"CLAUDE_CODE_TMPDIR={tmp_dir}"]


def claude_launcher() -> str:
    """The zsh words that start claude, before its own arguments.

    Plain `claude` is the ~/.zshrc function, which adds the channel flags and
    the fleet prompt file. Under --sandbox the sandbox script has to exec the
    real binary, so the function's two additions are spelled out here instead.
    Keep the two in step if the function changes."""
    if not SANDBOX_LEAD:
        return "claude"
    return (
        'extra=(); [[ -r $FLEET_PROMPT_APPEND ]] && '
        'extra=(--append-system-prompt-file "$FLEET_PROMPT_APPEND"); '
        f"bun {SANDBOX_SCRIPT} --config {SANDBOX_CONFIG} --lead {shlex.quote(SANDBOX_LEAD)} -- "
        '"$(whence -p claude)" "${CLAUDE_CHANNEL_FLAGS[@]}" "${extra[@]}"'
    )


# The private system-prompt add-on. Its path comes from the `checkout=` line of
# a machine-local config file, the same file the plugin's SessionStart hook
# reads. The ~/.zshrc `claude` function already passes the public prompt file
# with --append-system-prompt-file, and a second copy of that flag replaces the
# first (measured 2026-11-11), so the add-on rides --append-system-prompt as
# text instead. The two flags stack. zsh reads the file at launch, so an edit
# reaches the next spawn with no change here.
PRIVATE_OVERLAY_CONF_DEFAULT = "~/.config/team-lead/private-overlay.conf"
PRIVATE_PROMPT_RELPATH = os.path.join("plugin", "system-prompt-append.md")


def private_overlay_conf() -> str:
    return os.path.expanduser(os.environ.get("TEAM_LEAD_FLEET_PRIVATE_CONF")
                              or PRIVATE_OVERLAY_CONF_DEFAULT)


def private_prompt_path(conf_path: Optional[str] = None) -> Tuple[Optional[str], str]:
    """(path, "") when the add-on is readable, else (None, what is missing).

    Reads the config the way scripts/plugin_drift_check.py does: `key = value`
    with optional spaces, `#` comments, and the last line for a key wins."""
    conf_path = conf_path or private_overlay_conf()
    checkout = ""
    try:
        with open(conf_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == "checkout":
                        checkout = v.strip()
    except OSError:
        return None, f"{conf_path} (config file not found)"
    if not checkout:
        return None, f"{conf_path} (no checkout= line)"
    path = os.path.join(os.path.expanduser(checkout), PRIVATE_PROMPT_RELPATH)
    try:
        if os.path.getsize(path) > 0 and os.access(path, os.R_OK):
            return path, ""
    except OSError:
        pass
    return None, path


def private_prompt_warning(missing: str) -> str:
    bar = "!" * 72
    return (f"{bar}\n  WARNING: private system-prompt add-on is missing: {missing}\n"
            f"  Launching WITHOUT it.\n{bar}")


_PRIVATE_FLAG_CACHE: Optional[str] = None


def private_prompt_flag(conf_path: Optional[str] = None) -> str:
    """The zsh words that add the private prompt add-on, or "" with a loud warning.

    A missing add-on never stops a launch: a VM or any machine without the
    private checkout must still come up. Under --sandbox, zsh reads the file
    outside the sandbox and passes the text in, so a sandboxed lead gets it too.
    Resolved once per run (when conf_path is not given), so a fleet respawn
    warns once rather than once per session."""
    global _PRIVATE_FLAG_CACHE
    if conf_path is None and _PRIVATE_FLAG_CACHE is not None:
        return _PRIVATE_FLAG_CACHE
    path, missing = private_prompt_path(conf_path)
    if path:
        flag = f' --append-system-prompt "$(<{shlex.quote(path)})"'
    else:
        print("\n" + private_prompt_warning(missing), file=sys.stderr)
        flag = ""
    if conf_path is None:
        _PRIVATE_FLAG_CACHE = flag
    return flag


def spawn_session_tmux(session_name: str, path: str) -> bool:
    """Spawn claude in a detached tmux session via interactive zsh so the
    `claude` shell function in ~/.zshrc applies (channel + dev-channel flags).
    Returns True on success.

    Critical: bare /Users/.../bin/claude does NOT pick up the channel flags.
    Bryan's ~/.zshrc defines `claude()` as a function, not an alias, so it
    only loads when zsh sources .zshrc — i.e., interactive shell (-i).

    DISCORD_STATE_DIR is scoped per-session via `tmux new-session -e` so the
    peer doesn't accidentally inherit the team-lead's discord state (which
    would cause one Discord post to fan out to every peer).

    FEEDBACK_AGENT_NAME rides the same mechanism. Live-feedback attributes a
    peer's comments and suggested edits to this name with a stable colour;
    without it every peer posts as the shared "Agent" and a thread with three
    participants is unreadable. An agent CANNOT set this for itself — the
    plugin reads it at launch — so it has to come from the launcher, which is
    here. `session_name` is already the friendly display name the registry
    carries for each project, so it is the right value with no new field.

    Note the reconnect/restart split: an MCP reconnect re-spawns the child and
    picks up new tool schemas, but the child inherits the PARENT session's env,
    which was fixed at session launch. So a reconnected peer can have a new
    plugin's tools while still reporting the old (or no) agent name. Only a
    full session restart delivers both."""
    tmux_name = to_tmux_session_name(session_name)
    # Idempotent: kill any pre-existing tmux session with the same name
    subprocess.run([TMUX_BIN, "kill-session", "-t", tmux_name],
                   capture_output=True, timeout=3.0)
    # TWO names, and NEITHER flag reliably names the session on the phone.
    #
    # `-n <name>` is the LOCAL display name only -- pane title, agent picker,
    # terminal title. `claude --help` says exactly that, and an older comment here
    # claiming it also covered Remote Control cost a fleet that came back on the
    # phone as a set of unnamed strangers (`<machine>-ticklish-pie` and
    # friends) sitting beside the previous, still-correctly-named records. The
    # pane read the right name the whole time, so from the terminal it looked fine.
    #
    # `--remote-control <name>` is documented to take a name and MEASURED NOT TO
    # APPLY IT (2026-08-11): a session launched with
    # `--remote-control 'Some Session Name'` registered as
    # `<machine>-abstract-sunbeam`. Proof is the RC title for the session id
    # printed in that pane -- not the argv, which of course shows what we passed.
    # Untested whether a name with spaces is what gets rejected; single-token
    # names were never isolated. `/remote-control` offers no rename either
    # (Disconnect / QR / Continue only), so the ONLY rename today is by hand in
    # the claude.ai session list.
    #
    # Keep the flag anyway, for the half that DOES work: it connects RC at launch.
    # Without it every respawned session came up `/rc failed` and had to be
    # reconnected by hand before it appeared on the phone at all.
    #
    # Consequence to warn about before any respawn: a restart always creates a
    # NEW RC record with a NEW auto name, so it discards whatever the operator
    # renamed that row to.
    name_flag = f" -n {shlex.quote(session_name)}"
    rc_flag = f" --remote-control {shlex.quote(session_name)}"
    # A fresh session is spawned as bare `claude`. Note this also skips the
    # resume-from-summary dialog, so the post-spawn auto-accept has one fewer
    # prompt to answer -- it polls for whatever appears and is unbothered.
    claude_invocation = (
        claude_launcher()
        + resume_flag(path)
        + name_flag
        + rc_flag
        + (f" --model {shlex.quote(MODEL)}" if MODEL else "")
        + direct_channel_flags(path)
        # Last, so `-n <name>` comes before the add-on text in argv. The
        # --mode running name parser reads ps output and takes the first ` -n `.
        + private_prompt_flag()
    )

    # Scope DISCORD_STATE_DIR per-peer to prevent discord-channel fan-out.
    ensure_no_discord_state()
    discord_dir = discord_state_dir_for(path)

    # The board the 0.1.182 Stop hook posts each turn's closing line to. Absent
    # from the env, the hook exits 0 and posts nothing -- so an unmapped project
    # spawns exactly as it did before, just without turn notes.
    wid = registry_workspace_id_for(path)
    workspace_env: List[str] = []
    if wid:
        workspace_env = ["-e", f"CW_WORKSPACE_ID={wid}",
                         "-e", f"FEEDBACK_WORKSPACE_ID={wid}"]
    workspace_env += account_env()
    workspace_env += session_tmp_env()
    try:
        workspace_env += remote_board_env(path, session_name)
    except BoardEnvError as e:
        print(f"  [error] not spawning {tmux_name}: {e}", file=sys.stderr)
        return False

    # `zsh -ic` sources ~/.zshrc and runs the inline command. The shell function
    # `claude` resolves to the full binary path + channel flags inside zsh.
    # `-e DISCORD_STATE_DIR=…` overrides the tmux server's inherited env for
    # this session only (the server may already be running with a different value).
    r = subprocess.run(
        [TMUX_BIN, "new-session", "-d", "-s", tmux_name, "-c", path,
         "-e", f"DISCORD_STATE_DIR={discord_dir}",
         # Both spellings. The plugin dual-reads permanently and lets the
         # new name win, so setting both is correct before AND after the
         # rename -- no flag-day ordering dependency on this file.
         "-e", f"CW_AGENT_NAME={session_name}",
         "-e", f"FEEDBACK_AGENT_NAME={session_name}",
         *workspace_env,
         "/bin/zsh", "-ic", claude_invocation],
        capture_output=True, text=True, timeout=5.0,
    )
    if r.returncode != 0:
        print(f"  [warn] tmux spawn failed for {tmux_name}: {r.stderr.strip()}", file=sys.stderr)
        return False
    return True


# A live, ready-for-input session draws this footer under its prompt box. No
# startup dialog draws it — dialogs take the screen. Its presence is the signal
# that the dialog phase is over and the poller must stop sending Enter.
LIVE_PROMPT_MARKERS = [
    "auto mode on",
    "shift+tab to cycle",
    "bypass permissions on",
]

# How many trailing lines of the pane count as "where a dialog would be".
# Anything above this is scrollback — history, not a live prompt.
DIALOG_REGION_LINES = 20


def session_is_live(pane: str) -> bool:
    """True when the pane shows a session ready for input, not a dialog."""
    tail = "\n".join(pane.rstrip().splitlines()[-6:])
    return any(m in tail for m in LIVE_PROMPT_MARKERS)


def dialog_region(pane: str) -> str:
    """Only the bottom of the pane, where an ACTIVE dialog is drawn."""
    return "\n".join(pane.rstrip().splitlines()[-DIALOG_REGION_LINES:])


def tmux_capture_pane(session: str) -> str:
    r = subprocess.run([TMUX_BIN, "capture-pane", "-t", session, "-p"],
                       capture_output=True, text=True, timeout=3.0)
    return r.stdout if r.returncode == 0 else ""


def tmux_send_keys(session: str, *keys: str) -> bool:
    r = subprocess.run([TMUX_BIN, "send-keys", "-t", session, *keys],
                       capture_output=True, timeout=3.0)
    return r.returncode == 0


def tmux_send_enter(session: str) -> bool:
    return tmux_send_keys(session, "Enter")


def _option_text(line: str) -> str:
    """An option line without cursor, indent or a leading "N." number."""
    t = line.strip().lstrip("\u276f").strip()
    return re.sub(r"^\d+\.\s+", "", t)


def highlighted_line(pane: str) -> str:
    """The text of the selected option (the line led by the cursor), or ''."""
    for line in reversed(dialog_region(pane).splitlines()):
        if line.strip().startswith("\u276f"):
            return _option_text(line)
    return ""


KEY_WAIT_MAX_SEC = 3.0


def _press_and_wait(session: str, key: str, before: str) -> bool:
    """Send `key`, then poll until the highlight differs from `before`.
    False if the key failed or the highlight never changed (stale or at the
    end of the list)."""
    if not tmux_send_keys(session, key):
        return False
    waited = 0.0
    while waited <= KEY_WAIT_MAX_SEC:
        time.sleep(KEY_SETTLE_SEC)
        waited += KEY_SETTLE_SEC
        if highlighted_line(tmux_capture_pane(session)) != before:
            return True
    return False


def select_and_confirm(session: str, target: str, key: str,
                       max_presses: int = 5) -> bool:
    """Move the selection with `key` until the highlighted line starts with
    `target`, then press Enter. Enter is sent only when two consecutive reads
    of the highlight both match. Returns True if Enter was sent."""
    for _ in range(max_presses + 1):
        cur = highlighted_line(tmux_capture_pane(session))
        if cur.startswith(target):
            time.sleep(KEY_SETTLE_SEC)
            again = highlighted_line(tmux_capture_pane(session))
            if again.startswith(target):
                return tmux_send_enter(session)
            continue
        if not _press_and_wait(session, key, cur):
            return False
    return False


def account_screen(region: str) -> Optional[str]:
    """"confirm", "first" or None, told apart by the options shown (the first
    screen's header can still be in view on the confirm screen)."""
    options = [_option_text(l) for l in region.splitlines()]
    if ACCOUNT_CONFIRM_MARKER in options and ACCOUNT_CONFIRM_CHOICE in options:
        return "confirm"
    if ACCOUNT_FIRST_MARKER in options and any(
            p in region for p in ACCOUNT_DIALOG_PATTERNS):
        return "first"
    return None


def handle_account_dialog(session: str, region: str,
                          state: Dict[str, str]) -> Optional[bool]:
    """Answer the account-mismatch dialog or its confirm screen.

    `state` maps session -> the last account screen this poll answered. A
    screen still drawn after we answered it gets no key, since a second Enter
    would land on whatever prompt follows. The confirm screen is answered only
    after this session's first screen was. Returns None when the pane is not
    ours to handle, else whether Enter was sent."""
    kind = account_screen(region)
    if kind is None:
        state.pop(session, None)  # screen changed
        return None
    done = state.get(session)
    if kind == "first":
        if done == "first":
            return False  # still drawn; wait for the redraw
        if done is not None:
            return None
        sent = select_and_confirm(session, ACCOUNT_CHOICE, "Down")
        if sent:
            state[session] = "first"
        return sent
    # confirm screen
    if done == "first":
        sent = select_and_confirm(session, ACCOUNT_CONFIRM_CHOICE, "Up")
        if sent:
            state[session] = "confirm"
        return sent
    if done == "confirm":
        return False  # still drawn
    return None  # not a screen this session reached through us


def auto_accept_dialogs_tmux(session_names: List[str],
                             no_compact: bool = False) -> Dict[str, int]:
    """Poll each tmux session for known startup dialogs and dismiss them.

    Enter accepts the safe default in MOST of them ("use this MCP server",
    "I am using this for local development"). Two are answered Down+Enter
    instead, because their default is the wrong option:

    - the FOLDER-TRUST dialog, whose default is "No, exit" — a bare Enter kills
      the session it just spawned;
    - under no_compact, the RESUME dialog, whose default is "Resume from
      summary" — Down selects "Resume full session as-is" and keeps context.

    Polls up to DIALOG_POLL_MAX_ITER * DIALOG_POLL_INTERVAL_SEC seconds total.
    Returns {session: enters_sent}."""
    sent: Dict[str, int] = {s: 0 for s in session_names}
    pending = set(session_names)
    acct_state: Dict[str, str] = {}
    for _ in range(DIALOG_POLL_MAX_ITER):
        if not pending:
            break
        time.sleep(DIALOG_POLL_INTERVAL_SEC)
        still_pending = set()
        for s in pending:
            content = tmux_capture_pane(s)
            # STOP as soon as the session is live, whatever the scrollback says.
            # A dismissed dialog's text stays visible in the pane, so matching
            # DIALOG_PATTERNS against the whole capture keeps returning True
            # long after the dialog is gone — the poller then sends Enter every
            # DIALOG_POLL_INTERVAL_SEC for the rest of the window. On a resumed
            # session that pre-fills `/compact` in its input box, each surplus
            # Enter SUBMITS it: 2-4 queued compactions in 5 of 10 sessions on
            # 2026-08-03, defeating the --no-compact flag that was passed
            # specifically to preserve context.
            #
            # Same root error as the fleet's killer item: a pane is a render,
            # not state. Scrollback is history, not a live dialog.
            if session_is_live(content):
                acct_state.pop(s, None)
                continue  # drop from pending permanently
            region = dialog_region(content)
            # Checked before the bare-Enter branch: this dialog defaults to
            # "Exit Claude Code" and its confirm screen to "Go Back".
            acct = handle_account_dialog(s, region, acct_state)
            if acct is not None:
                if acct:
                    sent[s] += 1
                still_pending.add(s)  # confirm screen follows
                continue
            if any(p in region for p in DIALOG_PATTERNS):
                is_resume = any(p in region for p in RESUME_DIALOG_PATTERNS)
                is_trust = any(p in region for p in TRUST_DIALOG_PATTERNS)
                ok = (tmux_send_keys(s, "Down", "Enter")
                      if (is_trust or (no_compact and is_resume))
                      else tmux_send_enter(s))
                if ok:
                    sent[s] += 1
                still_pending.add(s)  # dialog may chain into another dialog
            else:
                still_pending.add(s)  # not live yet, still booting
        pending = still_pending
    return sent


def mcp_health_report() -> List[str]:
    """List which plugin MCP server processes exist under each claude session.

    READ THIS BEFORE TRUSTING THE OUTPUT: presence in this list is NOT evidence that
    a plugin's tools registered. It is only evidence that a process was started.

    When Claude fails to complete the MCP handshake with a plugin server, the child
    process is still spawned and still sits there — it just never gets spoken to. From
    outside, a broken server is INDISTINGUISHABLE from a healthy one:

      - CPU time?  No. A connected Discord gateway heartbeats at ~0.01s CPU, same as a
                   process that did nothing. (Tried it; false-positived the healthy peer.)
      - Sockets?   No. The healthy Discord child held zero ESTABLISHED sockets too.
      - Logs?      No. The failure is completely silent — no error, no warning, nothing.

    This is exactly how a peer lost its Discord channel for three days while looking
    perfectly healthy from every external angle (2026-07-13): process up, config valid,
    token valid, no errors — and simply unreachable.

    **The only reliable check is from INSIDE the session: ask the peer whether its tools
    actually surfaced.** Use this report to see what SHOULD be there, then confirm.
    """
    lines: List[str] = []
    try:
        ps = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,time=,command="],
                            capture_output=True, text=True, timeout=PS_TIMEOUT_SEC).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return lines

    kids: List[tuple] = []
    for row in ps.splitlines():
        f = row.split(None, 3)
        if len(f) < 4:
            continue
        try:
            pid, ppid = int(f[0]), int(f[1])
        except ValueError:
            continue
        kids.append((pid, ppid, f[2], f[3]))

    claude = get_running_claude_processes()   # {pid: {"cwd", "argv"}}

    for cpid in sorted(claude):
        cwd = claude[cpid].get("cwd") or "?"
        name = os.path.basename(cwd.rstrip("/")) or str(cpid)
        found = [label
                 for label, marker in EXPECTED_MCP_MARKERS.items()
                 if any(ppid == cpid and marker in cmd for (_p, ppid, _t, cmd) in kids)]
        if found:
            lines.append(f"  {name:<24} started: {', '.join(found)}")
    return lines


# --- destructive ops ---------------------------------------------------------

def kill_claude(pid: int) -> bool:
    """SIGTERM then SIGKILL the given claude PID. Returns True if killed."""
    try:
        subprocess.run(["kill", str(pid)], capture_output=True, timeout=3.0)
    except Exception:
        pass
    time.sleep(1.5)
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "pid="], capture_output=True, text=True, timeout=2.0)
        if r.stdout.strip():
            subprocess.run(["kill", "-9", str(pid)], capture_output=True, timeout=3.0)
            time.sleep(0.5)
    except Exception:
        pass
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "pid="], capture_output=True, text=True, timeout=2.0)
        return not r.stdout.strip()
    except Exception:
        return True


def sweep_orphan_hive_servers() -> int:
    """Kill any `bun … claude-hive-mcp/server.ts` process whose PPID is 1
    (re-parented to launchd after its parent claude died). Returns kill count."""
    try:
        ps_out = subprocess.run(
            ["ps", "-axww", "-o", "pid=,ppid=,command="],
            capture_output=True, text=True, timeout=PS_TIMEOUT_SEC,
        ).stdout
    except Exception:
        return 0
    killed = 0
    for line in ps_out.split("\n"):
        if "claude-hive-mcp/server.ts" not in line:
            continue
        m = re.match(r"^\s*(\d+)\s+(\d+)\s+", line)
        if not m:
            continue
        pid, ppid = int(m.group(1)), int(m.group(2))
        if ppid != 1:
            continue
        try:
            subprocess.run(["kill", "-9", str(pid)], capture_output=True, timeout=2.0)
            killed += 1
        except Exception:
            pass
    return killed


# --- target selection by mode -----------------------------------------------

def select_targets(mode: str, targets: List[Tuple[str, str]],
                   running: Dict[int, Dict[str, str]],
                   self_pid: Optional[int]) -> Tuple[List[Tuple[str, str]], List[int], List[Tuple[str, str]]]:
    """Return (to_spawn, to_kill, skipped_already_running).

    `to_spawn` is the list of (session_name, path) we'll launch new tabs for.
    `to_kill` is the list of PIDs we'll terminate before spawning.
    `skipped_already_running` is informational — projects we left alone.
    """
    # Map cwd → pid for direct path match.
    cwd_to_pid: Dict[str, int] = {}
    for pid, info in running.items():
        if info["cwd"]:
            cwd_to_pid[info["cwd"]] = pid

    def find_claude_for_project(project_path: str) -> Optional[int]:
        """Return the PID of a claude whose cwd is the project_path itself OR
        a subdirectory of it (e.g. a `.claude/worktrees/<branch>` worktree).
        Treats a worktree claude as "the project is alive" — see
        `feedback_respawn_scope.md` for the bug this avoids."""
        # Direct match wins.
        if project_path in cwd_to_pid:
            return cwd_to_pid[project_path]
        # Otherwise check for any cwd under the project path.
        prefix = project_path.rstrip("/") + "/"
        for cwd, pid in cwd_to_pid.items():
            if cwd.startswith(prefix):
                return pid
        return None

    to_spawn: List[Tuple[str, str]] = []
    to_kill: List[int] = []
    skipped: List[Tuple[str, str]] = []

    for name, path in targets:
        normalized = os.path.realpath(path)
        existing_pid = find_claude_for_project(normalized)

        if mode == "missing":
            if existing_pid is not None:
                skipped.append((name, path))
            else:
                to_spawn.append((name, path))
        elif mode in ("all", "running"):
            if existing_pid == self_pid and self_pid is not None:
                skipped.append((name, path))
            else:
                if existing_pid is not None:
                    to_kill.append(existing_pid)
                to_spawn.append((name, path))
        elif mode == "plugin":
            if existing_pid is None:
                to_spawn.append((name, path))
            elif existing_pid == self_pid:
                # Team Lead: never kill ourselves; flag if we lack the plugin
                if not has_fleet_plugin(running[existing_pid]["argv"]):
                    print(f"  [self] {name}: team-lead lacks plugin — restart this session manually to upgrade")
                skipped.append((name, path))
            elif has_fleet_plugin(running[existing_pid]["argv"]):
                skipped.append((name, path))
            else:
                to_kill.append(existing_pid)
                to_spawn.append((name, path))
        else:
            sys.exit(f"unknown mode: {mode}")

    return to_spawn, to_kill, skipped


# --- entrypoint -------------------------------------------------------------

HELP_TEXT = """\
respawn.py — Respawn Bryan's long-running Claude Code sessions in tmux.

Usage:
  python3 respawn.py [--mode MODE] [--execute] [--no-auto-accept]

Modes:
  --mode missing   (default) Spawn only for projects whose claude isn't running.
  --mode plugin    Kill+respawn any session lacking the fleet workspaces
                   plugin (canonical fleet plugin). Team Lead (self) is never
                   killed; flagged if it lacks the plugin.
  --mode all       Kill+respawn every respawn=true session, except the
                   team-lead (self).
  --mode running   Kill+respawn every session that is ACTUALLY running, at its
                   own cwd, ignoring the registry. This is the account-switch
                   mode: after Bryan runs /login, every session must restart or
                   it keeps the old account's MCP handshakes and the previous
                   session's env (compaction ceilings included). `--mode all`
                   is not a substitute — it misses respawn:false sessions and
                   relocates worktree sessions to the registry path.

Flags:
  --only <substr>  (repeatable) Restrict the mode to matching targets. Matches
                   the display name and the path, case-insensitively. Use it to
                   respawn ONE session — the peer the user is about to work in,
                   a session that needs a solo retry after losing its channels
                   to the MCP handshake race, or a task-driven peer being
                   brought up for one job. Naming a target also lifts the
                   `respawn: true` requirement: that flag gates bulk sweeps, not
                   a project you asked for by name, so `--mode missing --only
                   <name>` reaches a `respawn: false` entry.
  --exclude <substr> (repeatable) Leave a matching session alone even though the
                   mode would restart it. For peers that are mid-flight.
  --at <path>      (repeatable) Respawn a session at an EXPLICIT cwd, whether or
                   not anything is running there and whether or not the registry
                   knows the path. Use it when a WORKTREE session has died:
                   `--mode running` can only cycle what is alive, and `--mode
                   missing` spawns at the registry path, which resumes a
                   different conversation and brings the peer back blank. Kills
                   anything live at that cwd first, like `--mode running`.
  --resume-id <uuid> With exactly one --at: resume that conversation
                   (`claude --resume <uuid>`) instead of the newest one of its own. Use it
                   when that would pick the wrong transcript, e.g. the
                   cwd's project dir holds another peer's conversation. Refuses
                   unless <uuid>.jsonl is in that cwd's own project dir.
  --execute        Actually perform kills/spawns. Without this it's dry-run.
  --no-auto-accept After spawning, skip the post-spawn cleanup pass:
                     - polling new tmux panes for startup dialogs and sending
                       Enter to dismiss them (dev-channel, MCP approval,
                       resume-from-summary),
                     - sweeping orphan claude-hive-mcp servers.
                   Use this if you want to walk through panes by hand.
  --account-dir <path>
                   Start every spawned session on the subscription account
                   logged in to that config folder, by setting
                   CLAUDE_CONFIG_DIR for the spawn. Build the folder with
                   scripts/account_dir.py and run /login in it once first; the
                   script refuses a folder with no login recorded. Sessions
                   spawned without this flag use the default ~/.claude login,
                   so `--mode running` without it moves a session on a spare
                   account back to the main one.
  --sandbox <lead> Start the session inside the claude-workspaces lead sandbox,
                   under that lead's entry in its config, so it cannot read other
                   projects' folders. Takes exactly one target (one --only or one
                   --at), because each lead has its own entry.
  --model <name>   Start every spawned session on this model (an alias such as
                   `opus` or a full id). A resumed conversation can keep the
                   model it last ran on, so restarting without this flag may
                   leave a session on an old model.
  --no-compact     Answer the resume dialog with "Resume full session as-is"
                   instead of the default "Resume from summary". Peers come back
                   with their full context intact — nothing is summarized away.
                   Default (without this flag) is to compact on resume.

Behavior:
  - Reads ~/dev/ai-team-lead/registry.yaml and acts on every project
    with `respawn: true`.
  - Default behavior is safe (dry-run + missing-only). The destructive options
    require both --mode and --execute.
  - Team Lead's own claude session is identified by walking the parent process
    chain and is never killed.
  - Always launches via tmux. Names sessions after the project (lowercase +
    hyphens). Attach later with `tmux a -t <session>`. The `zsh -ic` form
    is required: bare `claude` does NOT pick up the channel/plugin flags
    because `claude` is a zsh function in ~/.zshrc, not an alias.
"""


def main() -> int:
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(HELP_TEXT)
        return 0

    # Before anything is killed or spawned: stop here, loudly, if this
    # machine's launch details cannot be read.
    local_values()

    execute = "--execute" in args
    auto_accept = "--no-auto-accept" not in args
    no_compact = "--no-compact" in args

    # --fresh: force EVERY spawned session to start with empty context, on top
    # of whatever the registry marks. Use it for a deliberate fleet-wide reset;
    # for the normal per-agent behaviour set `fresh_start: true` in the
    # registry instead and let this stay off.
    global FORCE_FRESH
    FORCE_FRESH = "--fresh" in args

    mode = "missing"
    if "--mode" in args:
        idx = args.index("--mode")
        if idx + 1 >= len(args):
            sys.exit("--mode requires a value (missing|plugin|all|running)")
        mode = args[idx + 1]

    # --exclude <substring> (repeatable): leave a session alone even though the
    # mode would otherwise restart it. Needed because a peer mid-flight should
    # not be killed for a fleet-wide config rollout — the rollout can wait for
    # it, and killing it costs whatever it had not checkpointed. Matches
    # case-insensitively against both the display name and the path, so
    # `--exclude live-feedback` catches "Live Feedback" and its repo path.
    excludes: List[str] = []
    for i, a in enumerate(args):
        if a == "--exclude":
            if i + 1 >= len(args):
                sys.exit("--exclude requires a value (session name or path substring)")
            excludes.append(args[i + 1].lower())

    # --only <substring> (repeatable): restrict the mode to these targets.
    #
    # This is how you respawn ONE session, and it exists because the two
    # situations that most need a single restart are the two where a fleet-wide
    # pass does damage. A peer the user is about to work in should come back
    # first rather than in stagger order; and a session that lost its channels
    # to the MCP handshake race has to be retried alone, since retrying it
    # inside another simultaneous wave just re-runs the race that broke it.
    # Before this flag both were done by hand, which is how a worktree session
    # gets respawned at the wrong path and silently starts blank.
    #
    # Matches case-insensitively against the display name and the path, same as
    # --exclude. With --mode running the path is the session's live cwd, so a
    # worktree substring selects the worktree session specifically.
    onlys: List[str] = []
    for i, a in enumerate(args):
        if a == "--only":
            if i + 1 >= len(args):
                sys.exit("--only requires a value (session name or path substring)")
            onlys.append(args[i + 1].lower())

    # --at <path> (repeatable): respawn a session at an EXPLICIT cwd, whether or
    # not anything is running there and whether or not the registry knows the
    # path.
    #
    # The gap it fills: `--mode running` can only cycle a session that is ALIVE,
    # and `--mode missing` spawns at the REGISTRY path. So when a worktree
    # session dies, neither mode can bring it back where it lived --- missing
    # mode resumes a different conversation in the parent repo and the peer
    # comes back blank, holding none of the work it was doing. Added 2026-09-04
    # after a reboot killed a worktree session mid-benchmark and the only way
    # back was a hand-rolled tmux spawn, which is exactly what this script
    # exists to prevent.
    ats: List[str] = []
    for i, a in enumerate(args):
        if a == "--at":
            if i + 1 >= len(args):
                sys.exit("--at requires a path (the cwd to respawn the session in)")
            ats.append(args[i + 1])

    # --account-dir <path>: spawn on a second subscription account's config
    # folder. An account running out is then a restart, not a /login typed at
    # the terminal.
    global ACCOUNT_DIR
    if "--account-dir" in args:
        idx = args.index("--account-dir")
        if idx + 1 >= len(args):
            sys.exit("--account-dir requires a path (the account's config folder)")
        ACCOUNT_DIR, problem = resolve_account_dir(args[idx + 1])
        print(f"Account folder: {ACCOUNT_DIR}")
        if problem:
            print(f"\n[abort] --account-dir {ACCOUNT_DIR}: {problem}", file=sys.stderr)
            return 2

    global MODEL
    if "--model" in args:
        idx = args.index("--model")
        if idx + 1 >= len(args):
            sys.exit("--model requires a model name or alias")
        MODEL = args[idx + 1]
        print(f"Model: {MODEL}")

    global RESUME_ID
    if "--resume-id" in args:
        idx = args.index("--resume-id")
        if idx + 1 >= len(args):
            sys.exit("--resume-id requires a conversation id")
        if args.count("--resume-id") != 1:
            sys.exit("--resume-id takes one conversation id")
        if len(ats) != 1 or "--only" in args:
            sys.exit("--resume-id takes exactly one --at <path> and no --only")
        if FORCE_FRESH:
            sys.exit("--resume-id and --fresh contradict each other")
        at_path = os.path.realpath(os.path.expanduser(ats[0]))
        if at_path in fresh_start_paths():
            print(f"Note: {at_path} is marked fresh_start in the registry; "
                  f"--resume-id overrides that for this run.")
        problem = resume_id_problem(at_path, args[idx + 1])
        if problem:
            print(f"\n[abort] --resume-id: {problem}", file=sys.stderr)
            return 2
        RESUME_ID = args[idx + 1]
        print(f"Resume conversation: {RESUME_ID}")

    global SANDBOX_LEAD
    if "--sandbox" in args:
        idx = args.index("--sandbox")
        if idx + 1 >= len(args):
            sys.exit("--sandbox requires the lead's name in the sandbox config")
        if args.count("--only") + args.count("--at") != 1:
            sys.exit("--sandbox takes exactly one target: one --only or one --at")
        SANDBOX_LEAD = args[idx + 1]
        print(f"Sandbox lead: {SANDBOX_LEAD}")

    # Also before anything is killed: a folder that cannot be made (its drive is
    # not mounted, say) would otherwise fail on the first spawn.
    try:
        session_tmp_env()
    except OSError as e:
        sys.exit(f"respawn.py: nothing killed, nothing spawned. "
                 f"session_tmp_dir cannot be used: {e}")

    running = get_running_claude_processes()
    self_pid = get_self_pid()

    if ats:
        # Explicit paths behave like `running` for kill purposes --- anything
        # live at that cwd is cycled --- but the target list comes from the
        # argument rather than from the process table, so a dead session is
        # reachable too.
        mode = "running"
        targets = []
        for raw in ats:
            path = os.path.realpath(os.path.expanduser(raw))
            if not os.path.isdir(path):
                sys.exit(f"--at path does not exist on disk: {path}")
            name = (registry_session_name_for(path)
                    or humanize(os.path.basename(path)))
            targets.append((name, path))
            print(f"  [at] {name} — {path}")
    elif mode == "running":
        if self_pid is None:
            print("\n[abort] --mode running kills every live session except the "
                  "team-lead, and get_self_pid() returned None — it cannot tell "
                  "which one is itself. Run from inside a claude session.",
                  file=sys.stderr)
            return 2
        targets = collect_running_targets(running, self_pid)
        if not targets:
            print("No running peer sessions found.", file=sys.stderr)
            return 1
    else:
        targets = collect_targets(named=bool(onlys))
        if not targets:
            print("No projects with respawn: true found in registry.yaml", file=sys.stderr)
            return 1

    print(f"Mode: {mode}")
    print(f"{len(targets)} target(s) "
          f"{'named by --at' if ats else 'from the live process table' if mode == 'running' else 'from registry.yaml'}.")
    print(f"Detected {len(running)} running Claude Code session(s); self_pid={self_pid}")

    # Self-protection: --mode all and --mode plugin can kill peers. If we
    # can't identify the team-lead's own PID, refuse to proceed in those
    # modes — the team-lead is in registry.yaml as `respawn: true` itself,
    # so without self_pid the kill loop would target it.
    if mode in ("all", "plugin") and self_pid is None:
        print(
            f"\n[abort] --mode {mode} requires identifying the team-lead's "
            "own claude PID via parent-process walk, but get_self_pid() "
            "returned None. Refusing to proceed because the team-lead is in "
            "registry.yaml with respawn:true and would be killed.\n"
            "Run from inside a claude session, or use --mode missing.",
            file=sys.stderr,
        )
        return 2

    if onlys:
        def is_only(name: str, path: str) -> bool:
            hay = f"{name} {path}".lower()
            return any(x in hay for x in onlys)
        kept = [t for t in targets if is_only(t[0], t[1])]
        if not kept:
            print(f"\n[abort] --only {onlys} matched none of the "
                  f"{len(targets)} target(s). Matched against display name and "
                  "path; run without --execute to see the target list.",
                  file=sys.stderr)
            return 1
        for name, path in kept:
            print(f"  [only] {name} — {path}")
        targets = kept

    if excludes:
        def is_excluded(name: str, path: str) -> bool:
            hay = f"{name} {path}".lower()
            return any(x in hay for x in excludes)
        kept = [t for t in targets if not is_excluded(t[0], t[1])]
        dropped = [t for t in targets if is_excluded(t[0], t[1])]
        for name, path in dropped:
            print(f"  [exclude] {name} — left running by request")
        if not kept:
            print("\n[abort] every target was excluded; nothing to do.", file=sys.stderr)
            return 1
        targets = kept

    to_spawn, to_kill, skipped = select_targets(mode, targets, running, self_pid)

    if skipped:
        print(f"\nLeaving alone ({len(skipped)}):")
        for name, path in skipped:
            print(f"  ✓ {name:25s}  {path}")

    if to_kill:
        print(f"\nWill KILL ({len(to_kill)} PIDs):")
        for pid in to_kill:
            info = running.get(pid, {})
            print(f"  - PID {pid}  cwd={info.get('cwd','?')}")

    if to_spawn:
        print(f"\nWill SPAWN ({len(to_spawn)}):")
        for name, path in to_spawn:
            print(f"  + {name:25s}  {path}")
            print(f"    {context_note(path)}")
        print(f"  on {'account folder ' + ACCOUNT_DIR if ACCOUNT_DIR else 'the default ~/.claude login'}")
        # Resolve the add-on now, so a dry run shows a missing one.
        if private_prompt_flag():
            print(f"  with the private system-prompt add-on")
    else:
        print("\nNothing to spawn.")

    if not (to_kill or to_spawn):
        return 0

    shared = shared_conversations(to_spawn)
    if shared:
        for line in shared:
            print(f"  [error] {line}", file=sys.stderr)
        print("Refusing to run: two sessions must not write to one conversation. "
              "Give one its own with --at <path> --resume-id <uuid>, or start it "
              "empty with --only <name> --fresh. Nothing was killed.",
              file=sys.stderr)
        return 1

    # Check every remote-board env before anything is killed: a peer killed
    # and then refused a spawn is a peer gone, not a peer left alone.
    board_errors = []
    for name, path in to_spawn:
        try:
            if any(a.startswith("CW_BASE_URL=") for a in remote_board_env(path, name)):
                print(f"  {name}: board served from another host (registry board_* fields)")
        except BoardEnvError as e:
            board_errors.append(f"{name}: {e}")
    if board_errors:
        for err in board_errors:
            print(f"  [error] {err}", file=sys.stderr)
        print("Refusing to run: fix the registry board_* fields first. Nothing was killed.",
              file=sys.stderr)
        return 1

    if not execute:
        print(f"\nDRY RUN — pass --execute to do it for real.")
        return 0

    # ---- destructive phase ----

    if to_kill:
        print("\n[kill] Terminating sessions...")
        for pid in to_kill:
            info = running.get(pid, {})
            if kill_claude(pid):
                print(f"  killed PID {pid}  cwd={info.get('cwd','?')}")
            else:
                print(f"  WARN: PID {pid} may still be alive")
        time.sleep(2.0)

    spawn_failures = 0
    spawned_tmux_sessions: List[str] = []

    if to_spawn:
        print(f"\n[spawn] Creating {len(to_spawn)} detached tmux session(s) via `zsh -ic` (so the `claude` shell function applies channel flags)...")
        for i, (name, path) in enumerate(to_spawn):
            # Stagger: never start two sessions' plugin MCP servers at once.
            # See SPAWN_STAGGER_SEC — simultaneous starts lose the handshake race
            # and silently strip channels off peers.
            if i > 0:
                # A Discord-bearing session has a gateway handshake to win on top
                # of the usual plugin MCP handshakes, and it is the one observed
                # losing the race (2026-07-13, 2026-07-24). Give it a quiet start.
                has_discord = discord_state_dir_for(path) != no_discord_state_dir()
                time.sleep(DISCORD_STAGGER_SEC if has_discord else SPAWN_STAGGER_SEC)
            if spawn_session_tmux(name, path):
                tmux_name = to_tmux_session_name(name)
                spawned_tmux_sessions.append(tmux_name)
                print(f"  spawned tmux:{tmux_name}  cwd={path}")
            else:
                spawn_failures += 1

    if not auto_accept:
        print("\n[done] --no-auto-accept set; skipping post-spawn cleanup.")
        return 1 if spawn_failures else 0

    # ---- post-spawn auto-accept + cleanup ----

    if spawned_tmux_sessions:
        resume_mode = ("full session as-is (--no-compact)" if no_compact
                       else "from summary (compacts)")
        print(f"\n[accept] Polling {len(spawned_tmux_sessions)} tmux session(s) for startup dialogs "
              f"(MCP approval, dev-channel; resume -> {resume_mode})...")
        sent = auto_accept_dialogs_tmux(spawned_tmux_sessions, no_compact=no_compact)
        for s, n in sent.items():
            if n:
                print(f"  keys x{n} -> tmux:{s}")

    # Post-spawn MCP health. "The process is running" is NOT evidence a plugin's
    # tools registered — a never-handshaken MCP server looks identical to a healthy
    # one from the process table. Report what each server has actually DONE.
    if spawned_tmux_sessions:
        print("\n[health] Plugin MCP servers STARTED per session:")
        for line in mcp_health_report():
            print(line)
        print("\n  ⚠ This proves a process started — NOT that its tools registered.")
        print("    A failed MCP handshake leaves the child process running and silent:")
        print("    no error, no log, same CPU, same sockets as a healthy one. A peer in")
        print("    that state looks fine from every external angle and is simply unreachable")
        print("    on its channel. (Cost us a dead Discord channel for 3 days, 2026-07-13.)")
        print("\n    VERIFY FROM INSIDE: ask each peer whether its tools actually surfaced")
        print("    (e.g. hive-message it: \"do you have your discord / live-feedback tools?\").")
        print("    That is the only check that means anything. Do not skip it.")

    # Sweep orphan hive servers (only relevant if we killed something).
    if to_kill:
        print("\n[sweep] Killing orphan claude-hive-mcp servers (PPID=1)...")
        n = sweep_orphan_hive_servers()
        print(f"  killed {n} orphan(s)")

    print("\nDone." if not spawn_failures else f"\nDone with {spawn_failures} spawn failure(s).")
    return 1 if spawn_failures else 0


if __name__ == "__main__":
    sys.exit(main())
