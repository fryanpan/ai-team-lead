# Project: AI Team Lead (Team Lead + Metaproject)

## Killer item — a tmux pane is a render, not state

**Never claim a session is blocked, waiting, stuck, holding a message, or BUSY / mid-task based on `tmux capture-pane`.** The pane shows pixels; it cannot show what a session received. Check its transcript first — `~/.claude/projects/<cwd with / _ . replaced by ->/*.jsonl` — and find the last turn it actually processed. If it processed anything after the supposed blocker appeared, it was never blocked. **"esc to interrupt" in the footer is a render like everything else** — reading it as "busy" made a peer get skipped as mid-task while it sat idle.

**Text on the `❯` line is not the editor — it is usually a GHOST over an empty one.** Not a draft, not pending, not blocking, and frequently not *there*. A box rendering `Cancelled Fantastic` had an empty editor; `C-u`, `C-e`+`C-u` and `C-a`+`C-k` all did nothing because there was nothing to delete. **A ghost can also appear AFTER you clear real text, and it can render as a command.** One peer's editor genuinely held a stray two-character sentinel — a fresh sentinel appended to it, which is how that was established — and clearing it left the pane rendering `/compact`, surviving `C-u` and `C-a`+`C-k`, until another sentinel replaced it. Read as pending text, the obvious next keystroke there is Enter. **The only way to know is to type one sentinel character and read back whether it replaced or appended.** Until you do, say "the pane renders X", never "the user has unsent text."

**Never bake pane-inference into a script.** A wrong reading in conversation costs one turn; the same reading compiled into a tool keeps making the error forever.

**Driving a pane is riskier than reading one.** Typing `/` opens the command palette, and a stray Down+Enter fires whatever is highlighted.

This is the most repeated correction in this project — it has produced a fabricated quote encoded into CRM records, a fabricated five-day fleet blocker escalated across three daily reviews, six non-existent "unsent messages" reported to the user as his own words, and an idle peer skipped as busy three times in one hour. Same family as trusting the process table for MCP health. **An external surface is not state. Read the transcript.**

## Overview

Cross-project team-lead and management toolkit. Two roles: **Team Lead** handles DMs, routes work, tracks tasks across managed products, and coordinates the agent fleet. **Metaproject** reviews and scaffolds other projects, reading from their main worktrees and proposing changes via GitHub PRs.

`registry.yaml` maps each managed project to its local path, GitHub repo, and Linear team.

## The rules that fire

- **Before reading from a project**, `git -C <path> pull --ff-only`. If it fails, investigate before reading.
- **Read a peer's transcript by its tail only:** `tail -c 30000000 <file> > <scratch file>`, then parse that file. A long-lived peer's `.jsonl` reaches several GB, and `open(path).read()` on one set off critical swap alerts on 2026-11-20 and again on 2026-12-13, though `learnings.md` already held the fix.
- **A registry entry with no `repo` field is a plain local folder, not a git repo.** Run no git commands at all against it — no pull, no status, no PR flow. Read and edit directly.
- **Never edit files in other project repos.** Propose via `gh pr create --repo <repo>`, or delegate to the owning agent. The GitHub MCP is unreliable for private and new repos — use `gh`.
- **Always read from the main worktree** at `~/dev/{project}`. Feature-branch worktrees may hold in-progress work.
- **`ai-team-lead` is PUBLIC.** No project names in commit messages, PR descriptions, or code comments — use `registry: add new project`, never the name. PR descriptions cover what changed in *this* repo only.
- **Never subscribe to another agent's board or docs.** No `attach_agent`, `watch_doc` or `subscribe: true` on anything outside the Team Lead board, and unwatch any that slip in (`list_watched_docs` shows them). Every event from another board costs a full-context turn and is never Team Lead's to answer. When you need something from another board, read it once (`get_doc`, `get_thread`, `list_tasks`) or message its lead. Bryan, 2026-09-14: *"You do not need to know immediately."*
- **When creating or editing a skill**, follow `superpowers:writing-skills` plus `plugin/team-lead-fleet/rules/skill-authoring.md`.

## Agent lifecycle — lean fleet

A peer session runs only when it has live work: this week's committed goals, an always-up agent, or a task the user just handed it. Idle agents cost cache-read tokens every turn.

**Task-driven:** bring the one session up (`/respawn-sessions --only <name>`), hand off the goal and let it own the loop, then spin it down (`/shutdown-session`) when the task is done — checkpoint first if it is mid-flight. Track the pending shutdown.

**Leave running:** always-up agents (`project_always_up_agents` memory) and peers on this week's committed goals. Their lifecycle belongs to `/weekly-plan`, not to ad-hoc cleanup.

**Never hand-roll `tmux new-session ... claude`. Always go through `respawn.py`.** The command looks like a one-liner and is not: the script also passes `CW_AGENT_NAME` + `FEEDBACK_AGENT_NAME` (board identity), scopes `DISCORD_STATE_DIR` per peer, dismisses the startup dialogs, and sweeps orphan MCP servers. A hand-written spawn drops all four and the session still comes up looking healthy — it registers on the hive, takes turns, reads the board, and only fails on its first **write**, which is the surface where it would have reported the problem.

The trigger is always "the mode didn't cover my case" — a `respawn: false` entry, a worktree path, a project the registry never got. **That is a reason to read `--help`, not to leave the script.** `--mode running` already handles every one of them; it existed and was documented for exactly this, and got bypassed anyway on 2026-09-01, twice in fifteen minutes. If a case genuinely has no mode, add one.

## Layout

| Path | Holds |
| --- | --- |
| `plugin/team-lead-fleet/` | Canonical fleet-wide skills + alwaysApply rules. Every peer enables this plugin. |
| `.claude/settings.json` | Team-Lead's permissions, hooks and env. Local file, not tracked. |
| `.claude/skills/`, `.claude/rules/` | Team-Lead's own. Fleet-shared entries are **symlinks** into the plugin — single source of truth. `claude-hive-peer.md` is peer-only and deliberately not symlinked here. |
| `docs/process/` | This project's learnings + retros |

Gitignored and symlinked into worktrees by `./scripts/setup-private.sh`: `registry.yaml`, `docs/process/retrospective.md`, `docs/process/propagation-log.md`, `docs/process/aggregation-log.md`.

**This machine's own values are not in the repo.** Hostnames, local service addresses, launchd job names and session launch details live in the `local:` block of `registry.yaml`. `scripts/local_config.py` reads them and `registry.yaml.example` lists every key. A script that cannot read a value it needs stops and says which one; never give it a built-in value to fall back to. After you change the block, rerun `python3 scripts/install_healthcheck.py` from the main checkout. It copies what the launchd jobs need into the deploy root, including the path of the checkout it runs in, so it refuses to run from a linked worktree. It also stops, changing nothing, when a launchd job already runs one of its programs under a label the block does not name (a run with `--no-agent` creates no job and skips that check).

**`.claude/settings.json` is local too.** Git does not track it. The main worktree's copy is the live one, and `setup-private.sh` never replaces it: it only restores a missing one. Each other worktree gets its own copy, taken once, so a write there does not change the main file and a later change to the main file does not reach it. **Do not switch the main worktree to a commit from before 2026-11-17**: git overwrites an ignored file on checkout, so the live settings are replaced by that commit's copy and removed on the way back. `setup-private.sh` keeps a copy in the git directory on every checkout and merge and restores from it, so only edits made since the last one are lost. One-time after a fresh clone: `git config core.hooksPath .githooks`.

**This repo is public, so anything describing how the fleet is defended lives in a private companion checkout**, named by the `checkout=` line of `~/.config/team-lead/private-overlay.conf`: security rules, gate details, machine layout, hostnames and accounts, which agent reads which inbox or channel. Never name that repo in this one. Its rules reach every session through this plugin's SessionStart hook. `docs/process/learnings.md` and `docs/process/fleet-ops.md` are symlinks into it (setup-private.sh, also run on pull). Commit and push edits to them there, not here. Its README has the ship steps.

## Read on demand — NOT loaded into context

- **`docs/process/learnings.md`** — searchable archive of past failures. Grep it when you are about to debug, deploy, or trust a surface: an MCP server looks broken, a plugin update seems not to have landed, a check reports clean, a launchd job fails, a peer looks blocked, you are about to delete or overwrite something. Anything that must fire *without* a lookup belongs in a rule or the killer item above, not in here. It is a symlink: a recursive grep skips it, so name the file.
- **`docs/process/fleet-ops.md`** — the health checker, the deploy root and its sandbox limits, the pre-push leak gate, and how to trace whether a channel event reached a session. Read it before editing any of those, or before saying a session never got a message.
