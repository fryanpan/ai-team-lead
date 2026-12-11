#!/bin/bash
# Autonomous team-lead self-respawn (macOS-safe).
#
# Problem: the team-lead runs as a bare `claude --continue` process (not in tmux),
# so it can't restart itself — a dying process can't revive itself, and a detached
# respawn needs a pty. So: arm a DETACHED job that outlives us, then kill self. The
# job waits for the old process to exit, then spawns a fresh team-lead into a tmux
# session on the current binary + plugin set, resuming this conversation via
# --continue.
#
# POSTMORTEM (2026-07-11) — why this script is shaped the way it is. DO NOT
# "simplify" either invariant away:
#
#   The original used `setsid`, which DOES NOT EXIST ON macOS. The detach failed with
#   "setsid: command not found" — and the script fell straight through to
#   `kill $SELF_PID` anyway. Net: the team-lead killed itself with no revival path
#   armed and stayed down ~16h until a human noticed. Hence:
#
#     1. DETACH VIA python3 os.setsid(). macOS has no setsid(1). We need a real new
#        session so the job escapes the dying team-lead's process group. nohup+&+
#        disown alone is NOT sufficient — that only ignores SIGHUP, it does not
#        escape the process group.
#     2. NEVER KILL SELF UNTIL THE JOB PROVES IT ARMED. The detached job's first act
#        is to touch a sentinel file; we block on that sentinel and ABORT (leaving
#        the team-lead alive) if it never appears. A failed detach must cost nothing.
#
#   The general rule this encodes: a script that kills its own caller must prove the
#   revival path is live BEFORE it pulls the trigger.
#
# Usage:  self-respawn.sh <team-lead-claude-pid>
# The caller passes its own claude PID, discovered via the parent-process walk (the
# top-level …/bin/claude ancestor, NOT the hive-mcp child). No PID is hard-coded.
#
# Result: ~10-20s with no team-lead, then it's back in tmux session `team-lead`,
# same conversation (--continue), named "Team Lead". Reconnect with
# `tmux a -t team-lead` or via Remote Control (it re-registers on the hive + RC).

set -u

SELF_PID="${1:?usage: self-respawn.sh <team-lead-claude-pid>}"
# The MAIN checkout, also when this copy of the script sits in a linked
# worktree: git's common directory is the main checkout's `.git`, and its
# parent is the checkout. Not found means stop here, before anything is killed.
TL_HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
if [ -z "${TL_DIR:-}" ]; then
  TL_COMMON="$(git -C "$TL_HERE" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"
  case "$TL_COMMON" in
    /*/.git) TL_DIR="${TL_COMMON%/.git}" ;;
    *) TL_DIR="" ;;
  esac
fi
[ -n "$TL_DIR" ] || { echo "ABORT: could not find the main checkout from $TL_HERE (git rev-parse --git-common-dir gave '${TL_COMMON:-}'). Set TL_DIR to it. Not killing self."; exit 1; }
TL_SESSION="${TL_SESSION:-team-lead}"
TL_NAME="${TL_NAME:-Team Lead}"
# The board this session posts end-of-turn notes to. claude-workspaces 0.1.182 moved
# the note route under the board and made the Stop / PermissionDenied hooks read it
# from the LAUNCH ENV: readWorkspaceId consults CW_WORKSPACE_ID then
# FEEDBACK_WORKSPACE_ID and has no third fallback. respawn.py passes it for every
# peer; this script did not, so the team-lead came back named but board-less and its
# hook exited 0 posting nothing -- silent by design, and indistinguishable from a
# session that simply had quiet turns. Measured 2026-09-17: 1 record in 24h on this
# board across a night of continuous work. Read from the registry so it cannot drift.
TL_WORKSPACE="${TL_WORKSPACE:-$(sed -n '/^  ai-team-lead:/,/^  [a-z0-9_-]*:$/p' "$TL_DIR/registry.yaml" 2>/dev/null | sed -n 's/^    workspace_id:[[:space:]]*\([^[:space:]#]*\).*/\1/p' | head -1)}"
TMUX_BIN="${TMUX_BIN:-/opt/homebrew/bin/tmux}"
# 1 = answer the resume dialog with "Resume full session as-is" (keep full context).
# 0 = take the default "Resume from summary" (compacts on resume).
TL_NO_COMPACT="${TL_NO_COMPACT:-0}"
LOG="${TL_SELFRESPAWN_LOG:-/tmp/tl-selfrespawn.log}"
ARMED="/tmp/tl-selfrespawn.armed.$$"

# ---- the zsh command the new session runs ----
# The private system-prompt add-on, from the `checkout=` line of the machine-local
# overlay config. Same lookup and same flag as respawn.py's private_prompt_flag():
# --append-system-prompt as text, because a second --append-system-prompt-file would
# replace the public one the ~/.zshrc function passes. zsh reads the file at launch.
# Missing add-on: warn loudly and launch anyway.
OVERLAY_CONF="${TEAM_LEAD_FLEET_PRIVATE_CONF:-$HOME/.config/team-lead/private-overlay.conf}"
# Parsed like plugin_drift_check.py: `checkout = x` allowed, CR and spaces trimmed, last line wins.
PRIVATE_CHECKOUT=$(sed -n 's/^[[:space:]]*checkout[[:space:]]*=[[:space:]]*//p' "$OVERLAY_CONF" 2>/dev/null | tr -d '\r' | sed 's/[[:space:]]*$//' | tail -1)
PRIVATE_PROMPT=""
[ -n "$PRIVATE_CHECKOUT" ] && PRIVATE_PROMPT="${PRIVATE_CHECKOUT/#\~/$HOME}/plugin/system-prompt-append.md"
TL_ZSH_CMD="claude --continue -n '$TL_NAME' --remote-control '$TL_NAME'"
if [ -n "$PRIVATE_PROMPT" ] && [ -s "$PRIVATE_PROMPT" ] && [ -r "$PRIVATE_PROMPT" ]; then
  # %q, not hand-written quotes: a path holding a ' must not break the command.
  TL_ZSH_CMD="$TL_ZSH_CMD --append-system-prompt \"\$(<$(printf '%q' "$PRIVATE_PROMPT"))\""
else
  if [ -z "$PRIVATE_CHECKOUT" ]; then MISSING="$OVERLAY_CONF (no checkout= line, or file not found)"; else MISSING="$PRIVATE_PROMPT"; fi
  BAR='!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!'
  printf '%s\n  WARNING: private system-prompt add-on is missing: %s\n  Respawning WITHOUT it.\n%s\n' "$BAR" "$MISSING" "$BAR" | tee -a "$LOG" >&2
fi
# The new session's command must parse as zsh. Check it here, while failing is free.
if ! ZSH_ERR=$(/bin/zsh -n -c "$TL_ZSH_CMD" 2>&1); then
  echo "ABORT: the respawn command does not parse as zsh ($ZSH_ERR): $TL_ZSH_CMD — not killing self." | tee -a "$LOG"
  exit 1
fi
# Quoted once for the job's bash, which hands the string to `zsh -ic`.
TL_ZSH_CMD_Q=$(printf '%q' "$TL_ZSH_CMD")
# Print the quoted command exactly as the job embeds it, and stop, touching nothing. For tests.
if [ "${SELF_RESPAWN_PRINT_CMD:-0}" = "1" ]; then
  printf '%s\n' "$TL_ZSH_CMD_Q"
  exit 0
fi

# ---- pre-flight: every failure here happens BEFORE we touch self ----
[ -x "$TMUX_BIN" ] || { echo "ABORT: tmux not executable at $TMUX_BIN — not killing self."; exit 1; }
[ -d "$TL_DIR" ]   || { echo "ABORT: TL_DIR does not exist: $TL_DIR — not killing self."; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "ABORT: python3 required for the detach — not killing self."; exit 1; }
# An EMPTY board id is worse than a missing one: `-e CW_WORKSPACE_ID=''` sets the
# variable rather than leaving it unset, and readWorkspaceId's fallback chain only
# moves on when the first name is absent. So a registry edit that breaks this
# lookup would come back looking exactly like the bug we just fixed, and the only
# symptom is an Activity tab that quietly stays empty. Fail here, where failing is
# free, rather than after the session is gone.
case "$TL_WORKSPACE" in
  w-*) ;;
  "")  echo "ABORT: no workspace_id found for ai-team-lead in $TL_DIR/registry.yaml — respawning without it would come back board-less and silent. Not killing self."; exit 1 ;;
  *)   echo "ABORT: workspace_id '$TL_WORKSPACE' is not a w- board id — refusing to post this session's notes to whatever that names. Not killing self."; exit 1 ;;
esac
kill -0 "$SELF_PID" 2>/dev/null || { echo "ABORT: pid $SELF_PID is not alive (wrong PID?) — not killing anything."; exit 1; }

# Where the new session keeps its scratch files: respawn.py gives every peer the
# same one. Read here, where failing is free.
TL_TMP_DIR=$(python3 "$TL_DIR/scripts/local_config.py" session_tmp_dir) && [ -n "$TL_TMP_DIR" ] \
  || { echo "ABORT: session_tmp_dir could not be read from the local: block of registry.yaml — not killing self."; exit 1; }
TL_TMP_DIR="${TL_TMP_DIR/#\~/$HOME}"
{ mkdir -p "$TL_TMP_DIR" && chmod 700 "$TL_TMP_DIR"; } \
  || { echo "ABORT: could not create $TL_TMP_DIR — not killing self."; exit 1; }

rm -f "$ARMED"

# ---- the detached respawn job ----
# Unquoted heredoc: $VARS expand NOW; \$… stays literal for the job's runtime.
# -e CW_AGENT_NAME: without it claude-workspaces gives this session no stable agent
# identity, so (a) every comment it posts is attributed to "Agent" and (b)
# set_workspace_lead returns subscriptionPersisted:false — the board subscription
# silently does NOT survive the respawn, so events stop arriving with no error.
# Must be -e: new-session ignores client env when the tmux server is already up.
# No -e DISCORD_STATE_DIR: the team-lead keeps its own shell/direnv discord state
# (unlike peers, which get an explicit override to prevent channel fan-out) —
# `zsh -ic` in TL_DIR restores it.
JOB=$(cat <<EOF
touch "$ARMED"   # FIRST ACT: tells the parent the revival path is live and it may die
echo "[\$(date)] armed (sentinel $ARMED); waiting for old team-lead (pid $SELF_PID) to exit" >> $LOG
for _ in \$(seq 1 60); do
  kill -0 $SELF_PID 2>/dev/null || break
  sleep 1
done
sleep 3
$TMUX_BIN kill-session -t $TL_SESSION 2>/dev/null
$TMUX_BIN new-session -d -s $TL_SESSION -e CW_AGENT_NAME='$TL_NAME' -e FEEDBACK_AGENT_NAME='$TL_NAME' -e CW_WORKSPACE_ID='$TL_WORKSPACE' -e FEEDBACK_WORKSPACE_ID='$TL_WORKSPACE' -e CLAUDE_CODE_TMPDIR='$TL_TMP_DIR' -c '$TL_DIR' /bin/zsh -ic $TL_ZSH_CMD_Q
echo "[\$(date)] spawned tmux:$TL_SESSION (rc=\$?)" >> $LOG
# Auto-accept startup dialogs.
# The resume dialog's DEFAULT option is "Resume from summary" — a bare Enter there
# COMPACTS us. Under TL_NO_COMPACT=1 we arrow down one and take "Resume full session
# as-is" instead, so we come back with full context. Every other dialog takes Enter.
for _ in \$(seq 1 25); do
  sleep 3
  pane=\$($TMUX_BIN capture-pane -t $TL_SESSION -p 2>/dev/null)
  if echo "\$pane" | grep -qE 'Resume from summary|Resume full session as-is'; then
    if [ "$TL_NO_COMPACT" = "1" ]; then
      $TMUX_BIN send-keys -t $TL_SESSION Down Enter
    else
      $TMUX_BIN send-keys -t $TL_SESSION Enter
    fi
  elif echo "\$pane" | grep -qE 'local development|Enter to confirm|future MCP'; then
    $TMUX_BIN send-keys -t $TL_SESSION Enter
  fi
done
echo "[\$(date)] self-respawn done" >> $LOG
EOF
)

# INVARIANT 1 — macOS-safe detach. python3's os.setsid() gives a real new session,
# so this job survives the team-lead's death.
nohup python3 -c "
import os, subprocess, sys
os.setsid()
subprocess.run(['/bin/bash', '-c', sys.argv[1]])
" "$JOB" >>"$LOG" 2>&1 &
disown 2>/dev/null || true

# INVARIANT 2 — do not die until the job proves it armed.
for _ in $(seq 1 15); do
  [ -f "$ARMED" ] && break
  sleep 1
done

if [ ! -f "$ARMED" ]; then
  echo "ABORT: respawn job never armed (no sentinel at $ARMED) — NOT killing self."
  echo "       The team-lead stays up; nothing lost. Inspect $LOG for the cause."
  exit 1
fi

rm -f "$ARMED"
echo "respawn job ARMED (log: $LOG); killing self (pid $SELF_PID) in 1s"
sleep 1
kill "$SELF_PID"
