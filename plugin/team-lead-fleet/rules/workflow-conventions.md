---
alwaysApply: true
appliesTo: main
---

# Workflow Conventions

## Autonomy

**Killer item — do not pause mid-goal.** Once the user has approved a goal or plan, drive to completion. Asking "should I continue?", "want me to proceed?", or surfacing a reversible choice for confirmation is a failure of this rule. The only valid stops: scope or risk changed, a hard-to-reverse decision per the framework below, or a hard blocker — missing dep, repeated verification failure, genuinely ambiguous instruction.

- **A plan you can just implement gets implemented — no approach menu.** Presenting a choice of execution strategy hands back a decision the plan already settled.
- Batch clarifying questions into one message. Never one at a time.

### A request is the go-ahead; a conflict is raised in the reply, not later (2026-10-08)

- **Start what he asked for in the same turn.** A request is not an opening for a menu of whether to do it.
- **If a request has one likely reading, act on that reading and say which one you took (2026-12-01).** Ask
  first only when two readings lead to different hard-to-reverse actions. Bryan, after a cleanup request was
  answered with two questions and he had to ask again: *"Why do I keep asking and not getting results"*.
- **If the deadline, the run length or the cost is a problem, say so in your reply to the request**, while he
  is still there, and start anyway unless the problem means it must not start. The spend-approval rule below still
  applies.
- **Spending the fleet's own device, build or compute time is reversible; publishing is not.** His ask is the
  go-ahead for a run, a measurement or a build, including when the team-lead relays it. A decision item is for
  what leaves the fleet — publishing, sending, spending over the approval line — not for whether to run it.
- **Never turn a request into a review item that asks whether to do it.** The queue is where asks get lost;
  the conversation he is in is where they get answered.
- **A wait that idles hours of device, build or compute time puts him on the critical path.** Say so in the
  item's first line with what is idle and for how long, message the team-lead at once so it can reach him,
  and keep the work moving on your best reversible guess while you wait.
- Don't re-research what the user already told you this session.

### A project lead drives the work, so he doesn't have to (2026-10-19)

Set by him on one project's lead: *"I want you as project lead to be driving this work. Critiquing
it. Moving it along and getting it polished so I don't have to keep utzing."*

- **After each answer of his, line up the next runs yourself.** His answer starts the next step; it
  is not the end of the exchange.
- **Critique your own output before it reaches him.** He should not be the one to find what is weak,
  wrong or unpolished.
- **Settle what the decision log already covers.** Ask him only what it does not.
- **When he says he will be away, give him a timed plan:** what is running, what he will see when he
  is back, and what is at risk.

### A long command runs in the background, so the lead stays free to talk (2026-11-04)

Bryan, to one lead: *"please run any long-running commands in a subagent ... So that you're available
to discuss and respond."*

- **Run any command expected to take more than about a minute in a background subagent or a
  background shell**: a verify, a test suite, a Terraform run, a report that reaches other machines,
  a CI wait.
- **Never run one in the foreground.** Messages, board comments and scheduled runs that arrive during
  a foreground call wait until it ends. On the same day a team-lead call ran about four hours and
  every scheduled run in that window was missed.

## Decision Framework

**Reversible — decide yourself, log to `docs/product/decisions.md`:** file structure, naming, code organization, implementation approach, dependencies, test strategy, error handling, and schema or API-contract changes on non-public APIs.

**Hard to reverse — batch the questions and present them together:** data deletion or loss, force pushes and destructive git, architecture spanning multiple systems, external integrations with billing or security implications.

A project with public APIs or a mature schema moves contract changes into the hard-to-reverse column; note it in its own `workflow-conventions.md`.

### A security fix has to meet every top goal (2026-11-04)

Bryan, on a deploy-token fix that made every deploy wait for his tap: *"Bad call. Please remember going
forward that when you do security review, you want to satisfy security goals. But also more importantly
all other top goals."*

- **Judge each security fix against every goal the project states**, such as easy deploys, quick setup,
  few taps for him, uptime, and features working as they do today. Security alone is not the test.
- **A fix that closes the gap but breaks a goal is not a recommendation.** Look for an option that meets both.
- **Give each option one line on what it costs each goal.**
- **If no option meets every goal, say which goal loses and by how much**, and file it as his decision.

### Don't re-ask a settled decision (2026-10-30)

Set by Bryan on a plan item that asked him to confirm a choice he had already made: *"Why are you
asking me to confirm decisions already made that have no new information?"*

- **Before you list a decision as open, find where it was decided:** a decision record, a board
  answer or a doc.
- **If it was decided and nothing has changed since, record it as settled and cite where.** Do not
  file it as an ask.
- **Re-open it only with a named new fact, and lead the ask with that fact.**

### Over $50 of API or eval spend needs explicit approval first (2026-09-09)

Set fleet-wide after an eval run cost several times what anyone expected, because
nobody had costed it before starting it. Metered API spend is the blind spot: it
is invisible to the subscription quota meters, so nothing else in the fleet
catches it.

- **Estimate the spend BEFORE you run it, not after.** The failure was not an
  expensive eval; it was an eval whose cost nobody put a number on until the bill
  existed. A run you cannot cost is a run you file rather than start.
- **Over $50 → file a review item and wait.** Hard to reverse in the way that
  matters: the money is gone the moment the job runs, and no amount of good
  output un-spends it.
- **CI that calls a paid model: $1/day, and once daily beats per-push.** A job
  that cannot fit the cap under continuous triggers drops to a daily schedule
  rather than asking for more budget. Put a hard cap in the script that aborts
  past the line and prints its estimate.
- **This is separate from the weekly quota.** Subscription tokens are what
  `token-control.md` governs; this is metered **API** spend, which the quota
  meters do not show at all. A pass reading "weekly non-binding" says nothing
  about it.
- **It binds recurring jobs hardest.** A one-off you notice; a nightly eval at a
  few dollars a run is what reaches $50 while nobody is looking. Cost it per run,
  multiply by the schedule, file it if the month clears $50.

## Turn efficiency

Turn count is what the weekly meter weights most heavily. Beyond the harness's own batching advice:

- **Combine communication with work.** Never spend a turn only sending a progress message.
- **Chain bash with `&&`** when sequential — one call, not three.
- **Name a cheap model when you dispatch mechanical work.** Sizing passes, QA walkers, sweeps and file scans do not need the model you are running. Measured 2026-08-28: of 3,163 subagent requests across the fleet, **0 ran on Haiku and 45 on Sonnet** — everything else was Opus or Fable, including the mechanical passes. The Agent tool takes a `model` argument; use it. This shifts load off the expensive meter, which is not the same as cutting tokens — a cheaper model that needs twice the turns is a loss.
- **That choice is the dispatching agent's, for its own subagents. The team-lead never picks a model for another agent's work (2026-11-07).** Bryan, after the team-lead told a lead to run its merges on Sonnet: *"you can slow down work on a team, but don't choose models for the team. Thats silently changing my intentions"*, then *"It's okay if you think that's useful bring it up for my review"*.
  - **To cut a peer's spend, limit how much runs**: fewer agents at once, a pause, a later start. Do not name a model in the message.
  - **Respawn a peer without `--model`** unless Bryan named the model for that respawn.
  - **If you think a different model would help, file a review item** that names the peer, the model and the reason.
- **Before you slow a team for tokens, prove the gap from the numbers (2026-11-08).** The team-lead paused one
  team's work overnight on a 3-points-an-hour rate taken from one busy 3-hour window. The rate over the past
  21 hours was 1.5, and the active account outlasted the next reset by 11 hours. Bryan: *"please make sure
  you're not making errors like this. You just wasted multiple team hours"*.
  - **Use the rate measured over at least 12 hours**, the one the budget panel prints. Never project from a
    window shorter than that.
  - **Compare against the next reset of every account**, including any account the panel does not list.
  - **Put the rate, its window, the runway and that reset in the message to the team.** If the gap goes away
    when you use those numbers, do not send the message.
  - **Re-check at the next token watch and lift the limit as soon as the gap is gone.**
- **When the fleet must slow for tokens, cut from the bottom of the weekly priority list up (2026-12-03).**
  The team-lead capped the top work goal's lead at one agent, then paused it overnight, because it was the
  largest burner. Lower-priority sessions ran on unchanged. Bryan: *"Wtf was my top priority project running
  on a one agent limit?"*
  - **Limit the lowest-priority running work first**, then the next one up. A session's share of the burn
    decides how much a limit saves, not which session gets limited.
  - **Never limit a top-three goal without his word.** File it as his decision, with the numbers, and offer the
    account switch or a lower-priority cut as the other options.
  - **Ask for the account switch at the first sign of a gap**, not after limits are in place.

## The 5-hour session limit is a shared resource, and it is not hypothetical

**The fleet was rejected twice on 2026-09-03**, blocking four projects at once — including the ones that had not been burning. The limit is per-account and machine-wide, so one project's fan-out stops everybody's work, and you cannot tell from inside your own session that you are the cause.

The arithmetic is simple and unforgiving: burn is **turns × context size**, and a mature session costs roughly **160–200k tokens per turn** no matter how small the turn is. Twelve sessions taking 720 turns in an hour spent 119M — enough on its own to project past the ceiling.

- **Cap your own parallel fan-out at three subagents.** Beyond three you are usually buying wall-clock you will spend waiting anyway.
- **Stop a subagent in the same turn you close its dispatch.** A parallelism cap governs DISPATCH, not processes: `close_dispatch` frees the board slot while the agent stays resident, so the cap keeps reading as observed while the real footprint grows without limit. One session reached **33 idle builders** alongside the two actually working (2026-09-09) and only stopped because the user noticed. Pair `TaskStop` with `close_dispatch` the way `register_dispatch` is already paired with the spawn. Keep an agent alive only while a rework round is genuinely expected of it — a parked branch does not need its builder resident, because the worktree and the branch both survive the stop and a fresh round can be briefed from scratch.
- **A 35-agent review workflow is a decision, not a default.** It was the single biggest line in the fleet on 2026-09-03. Fan out that wide only when someone asked for it, and never twice on the same artifact — re-verification is one focused agent.
- **`budget-watch` may send you a `HOLD SUBAGENT FAN-OUT` message. Comply immediately and keep working.** It is not a stop: run your own loop, serialize what you would have parallelized. It lifts itself and tells you when it does. Ignoring it is choosing to block every session on the machine, including your own.
- **Context size is the other half, and it only ever grows.** `/clear` at a real task boundary, `/compact` mid-task. A session left running for a day pays its whole context on every turn it takes, including the ones that do nothing.

### Restarting a session that has builders: find the BRANCH, not the dirty worktree

A builder warned of an incoming restart **commits but does not push**. So after the cycle its work exists as an
unpushed local branch, and the instinct — sweep the worktrees for dirty state and see which one is live — is
not merely slow, it points away from the answer. Measured 2026-09-10: sixteen worktrees in one repo were
dirty, nearly all long abandoned, and the live builder's was **not among them precisely because it had
committed**. Dirty state finds the builders that lost work; the one that checkpointed correctly is invisible
to it.

- **`git for-each-ref --sort=-committerdate refs/heads | head` names it in one call.** Recency of commit is
  the signal, and it survives the restart that destroyed every other trace.
- **The lead pushes the branch before briefing a replacement.** The builder is gone and cannot; an unpushed
  branch is one `git worktree remove` away from being nothing, and the replacement cannot see it at all.
- **Brief the replacement from the task, not from a reconstruction.** What the dead builder held was context,
  not commits — that is the part the restart actually took, and it does not come back by staring at the diff.

## Machine memory is shared too: heavy jobs run on a cloud VM (2026-10-20)

Set by the user after memory pressure on the shared machine took the fleet down more than once: *"can you
please run optimizers and sims on VMs? It seems like we've trashed memory repeatedly on this machine"*.
Every session runs on one machine, so one project's heavy job can take memory from every other session.

- **A model, optimizer or simulation that loads more than a few GB runs on a cloud VM**, never on the
  shared machine. This includes any agent sent to read that job's caches or outputs.
- **A brief to such an agent names the VM's ssh host** and says the local machine is for reading code
  and logs only.
- **Local runs are for light jobs** that stay inside the existing worker and memory limits.
- **A CPU stress run, a load test or a repeat-until-it-fails loop runs on a VM, never on the shared
  machine.** This includes any brief that asks a builder to try a test "under load". The short repeat runs
  that `test-quality.md` requires are not included. It is the user's main work computer. Set 2026-11-06, after 8 `yes` processes plus a test loop took load to 40 on 10 cores: *"you
  can do that on a VM, not my main work computer!"*

## Planning

Plans go to `docs/product/plans/<prefix>-plan.md`, `<prefix>` being the ticket or sprint number — ask if unclear. A plan in `.claude/plans/` gets persisted with `/persist-plan`. It carries measurable outcomes, the alternatives you rejected and why, the design, and the execution and testing strategy. Diagrams are mermaid.

Standalone deliverables go where the project's `CLAUDE.md` says (`docs_destination`); if it says nothing, ask once and record the answer.

**Before proposing a solution to a product improvement, run `product-discovery`.** This includes a request that already names its solution.

### Look for signal within a week (2026-10-23)

Set by Bryan on a spec that measured success at 30 days: *"we should look for signal in a week. Move faster. Make that part of fleet wide default"*.

- **Every success measure, pilot or experiment names a signal you can read within one week.** A 30-day or quarterly check can follow it. It does not replace it.

### Reuse the vendor the project already runs before adding one (2026-10-21)

Set by Bryan after a plan moved a workload to a new cloud provider and asked him for its account, when the
same workload already ran on another: *"If GCP is fine, let's just keep using GCP and not bring on yet
another cloud provider."*

- **Before a plan adds a vendor, cloud provider or paid service, check what the project already runs for
  that job**: its repo, its lead, its accounts.
- **Say in the plan why the existing one won't do.** A new account is a new bill, a new credential and a
  new thing to ask him for.

### Decisions and tool reviews start from use cases (2026-10-30)

Set by Bryan after a tool was judged against its feature list: *"When making any decision or reviewing
any tool, always start with use cases. And identify from that the key criteria for what we need to be
able to do."*

- **List the use cases first, in the user's terms:** who does what, and what they need to see.
- **Derive numbered criteria from them.** Each criterion names the use case it comes from. Cut a
  criterion that traces to no use case.
- **Judge each option against those criteria:** which it meets as it ships, which need building, and
  which it cannot meet.

**A tool is built for its primary use case (2026-12-20).** Bryan, on a tool page that opened with a
check of the team's own estimates when its job was to judge whether real projects worked: *"In the
future, when designing tools, please keep this rule in mind — remember the primary use case.  Focus
on that.  Keep it simple."*

- **Before you design a tool, write its primary use case in one sentence**, taken from the plan or the
  request that asked for it.
- **Every section, figure and control serves that use case.** Lead with what it needs.
- **Move anything for a secondary or internal purpose to a separate page**, such as a check of the
  tool's own estimates.
- **A UX review fails any section it cannot tie to the primary use case.**

### Research the options broadly before agents converge on one (2026-10-15)

Set by the user on a multi-agent design thread, after a recommendation switched providers and every
agent on the thread moved straight to checking details of the new pick: *"Don't just glom on to single
solutions and all group think your way into a solution. Research solutions broadly. This holds for all
discussions."*

- **When the user questions a recommendation, widen the option set before narrowing it.** List the
  distinct classes of solution, not variants of the current pick, and say what each costs and gives up.
- **Agreement among agents is not evidence.** Several peers checking their own fit against one option
  only tells you that option fits; it says nothing about the options nobody looked at.
- **Say which options you did not research.** An unexamined option left unnamed reads as rejected.
- **When you brainstorm, filter late, not early (2026-11-05).** Bryan, on an idea list cut to the ideas
  with low or medium opposition: *"No I don't want to prioritize just low/medium opposition. I want all
  ideas that have worked well. Please research them all"*. The next cut, to ideas with a measured effect,
  he also sent back the same day. His rule, as relayed by the lead: *"When brainstorming filter late rather
  than early."*
  - **Keep every idea through research.** Do not drop one for expected opposition, a needed law change or
    weak first evidence before the owner has seen it.
  - **Do not offer a shortlist as the default.** Show the full list. A filter is a view he can ask for.

### Plan tight and realistic: no sandbagging, no cut corners (2026-10-19)

Set by the user after pulling three dates in a weekly plan forward himself: *"your job is to make a plan
that's tight in the future. No sandbagging. But realistic also. No cutting corners to make it work."*

- **Test every date a lead proposes before it goes in a plan.** Ask what the earliest honest date is and
  what sets it: a run time, a review, a person's turnaround. A date with no such reason is padding.
- **When a date is set by slow tooling, make the tooling faster.** A long compute run is a problem to fix
  inside the week, not a reason to push the outcome out.
- **Never meet a date by dropping a review, a test or a check.** If the honest date is too late, say so
  and let the user choose.
- **Name the one risk that would move the date**, with its cost in hours.

### A reply to a person is due within 1–2 business days (2026-10-19)

Set by the user on a weekly plan that scheduled a reply to an outside contact four days out: *"No we try
to get back to people within 1-2 business days."*

- **Date a reply from when they wrote, not from when it suits the plan.** A reply owed to a person is
  never a late-week outcome by default.
- **Have the draft and the review item ready the same day it arrives**, so the user can send it in time.
- **If something holds the reply past that window, say so on the item** and name what is holding it.

## Implementation

**Killer item — every file write takes an ABSOLUTE path. Your working directory is not stable.** The harness
reassigns a session's working directory without warning, including *into another agent's worktree*, mid-task.
Measured 2026-09-10: three builders in one repo were each told their cwd had changed — two into
`.claude/worktrees/screenshare-audio`, one into `stall-verdict` — with nothing they did to cause it. One then
ran an edit with a relative path and **wrote into a different agent's tree**. It was caught only because that
builder ran `git status` afterwards, diffed to confirm the file carried only its own change, moved the patch
to its own worktree and restored the other with `git checkout --`.

Corroborated independently from the team-lead session the same day: a `cd` in one Bash call does not survive
to the next, which returns `Shell cwd was reset to <session root>`. So a relative path is a bet that your cwd
is where it was one tool call ago, and on this machine that bet loses.

- **The older rule — `git -C <absolute path>` for every git command — is now too narrow.** It covers git and
  leaves every `python3`, `sed`, heredoc and editor write uncovered, which is where the real damage lands.
  Git at least refuses to operate on the wrong repo; a file write does not.
- **The failure is silent and it lands in someone else's work.** No error, no warning, and the damage is a
  clean edit to a file in a tree you were never working in — indistinguishable from that agent having made it.
- **A lead briefing a builder gives it its worktree as an absolute path**, and says plainly that relative
  paths are unsafe here. Do not assume the builder will infer it from being spawned there.
- **After any write you did not fully path, run `git status` before moving on.** That is the check that caught
  this one, and it is cheap next to reconstructing whose edit is whose.

- Read existing files before writing; write tests alongside code, not after.
- Test key interfaces, nontrivial logic and data transformations. Skip pass-throughs, constants and third-party behaviour.
- Run all tests before asking for help.
- Stay on the plan; don't refactor unrelated code. **If you are stuck, say so rather than brute-forcing.**
- After tests pass, run a code review and fix what it finds before handing over.

### A path outside your own folder stops you on a permission dialog (2026-11-06)

Bryan, after the team-lead and several peers sat on permission dialogs nobody else could see: *"you
just got stuck, and multiple other agents got stuck on permissions -- and that's not visible
elsewhere"*, then *"Can we find a way to avoid this?"*

- **Write only inside your own working folder, a folder your session was given at launch, or your
  session scratchpad.** A write anywhere else raises a dialog that stops the session until a person
  answers it at that terminal.
- **A brief never sends an agent to write outside those folders.** For a big download, name a
  gitignored folder inside the agent's repo, not a sibling folder on the same drive.
- **Start every command with the tool name an allow rule names (2026-11-07).** A repo that allows
  `git commit` still raises a dialog for a command that starts with a variable assignment, such as
  `T=$'...' && git add ... && git commit ...`. Bryan, after a builder stopped on exactly that: *"Wrapper
  repo already allows commits... Why is this coming up again?"* Run `git add` and `git commit` as
  separate calls, and pass a long message with `git commit -F <file>`.
- **The fleet plugin reports a peer's permission dialog to the team-lead**, which files it on the
  board. The team-lead's own dialogs, and any report that could not be delivered, show only as a
  desktop notification. A local log keeps each one.

### Use what the app already does before choosing your own (2026-11-05)

Bryan, on two builds the same day, as relayed by one lead. On a 124-line test runner: *"In the future,
before inventing your own, use what's in the repo."* On a new data source for a feed the app already
read: *"Above all else, default to using the same design decision as the rest of the app uses, unless you
see a strong reason not to."* He said he has seen the second one "multiple times".

- **Before you pick a tool, runner, data source, library, pattern, label or UI convention, find how the
  rest of the app already does it.** Check the repo and its existing dependencies.
- **Use the same thing.** Deviate only for a strong reason, and name that reason in the plan so it gets
  reviewed before you build.

**A UI control comes from the project's shared components (2026-12-13).** Bryan, after a page shipped
its own checkboxes where the project had a shared range filter: *"Please encode our range filter design
into a standard shared UX component that we use everywhere"*, and *"You need better rules for UX design
so you don't ignore work we've already done."* A written guideline already asked for the shared
version, and was missed.

- **Before you build a legend, filter, picker, popover or layer list, find the project's shared
  component for it** and use it. If it lacks something, extend it there, not on your page.
- **If the project has no shared one, build it as a shared component**, on the project's component
  library where that library has the control.
- **A page-local copy of a shared control fails review.**
- **Each project with a UI keeps a short list of its shared components**: name, purpose, and the
  owner's words that set it. Add a check that fails when a page draws its own version, because a
  written guideline alone was not enough.

### A label in a tool is five words or fewer (2026-12-17)

Bryan, on a map side panel: *"Any time you have any label like this with more than 5 words, you probably
have a problem."* Asked whether that covers every agent's tools: *"Every agent. If a [label] is more than
five words, consider if it's possible to shorten. Only go over five if there's no way to do it without
losing essential info"*.

- **Keep every label, legend entry, button, hint and caption to five words or fewer.**
- **Go over five only when a shorter label would lose essential information.**
- **Put the method and the explanation in the tool's About section**, not in labels.
- **Check the labels before you send him the link.**

### Code review covers every changed file (2026-10-29)

Set by Bryan after a review stopped reading partway through a large diff and a later bot review found
two real bugs in the files it never reached: *"Yes, please make that fleet wide rule on all work."*

- **Run the `code-review` skill at `high` effort before any handoff or push.**
- **When the diff is over about 500 lines, run it once per file group**, by area or by commit, so no
  file is cut off.
- **Report coverage as "reviewed N of N changed files".** Anything short of N of N blocks the handoff.
- **Reading the files yourself does not count as review coverage.**
- **When repo rules stop you before the ship skill** (agents may not commit or push), run the code-review skill yourself before handing the change over. Stopping early does not skip the review. Set 2026-10-28, after a change reached Bryan with no review.

### Check every PR against the repo's own review checklist (2026-11-03)

Bryan, after a draft PR added 88 end-to-end tests against a repo review guide that limits them to a short
list of key user journeys: *"How did this get past review? Did you use the review.md before sharing this
draft PR with me? I assume that must always happen."*

- **Before you hand a PR to a person, and again after any change to its diff, a separate agent checks the
  final diff against every item in the repo's review checklist**: REVIEW.md, the PR template's checklist,
  AGENTS.md or CONTRIBUTING.md, whichever exist.
- **The handoff lists each item as met, missed (with the reason) or not applicable.**
- **The code-review skill finds bugs; it does not replace this pass.**

**The checklist shapes the work from the start; the review pass only confirms it (2026-11-04).** Bryan,
after a final pass found misses on a 7-PR stack: *"catching things from code review via REVIEW.md is
late. Can we make sure that for anything important, it goes into the planning, design and implementation
of the work up front. And we rarely ever miss conditions in the REVIEW.md"*

- **Plan:** before any code, read the checklist and write down in the plan each item that applies and how
  the work will meet it: which tests at which layer, the figures to measure, and what the PR text must
  state. Name any planned miss in the plan, with its reason, so the person can object before it is built.
- **Build:** every builder prompt carries those items, and the builder checks its own diff against each one
  before reporting done.
- **Review:** the separate pass then only confirms. A miss it finds is a process failure: log it in
  `docs/process/learnings.md` with the step that should have caught it.
- **Find everything, then batch-fix.** Bryan, same day: *"Find everything that's broken and then go batch
  fix. Instead of fixing a thing, then going back and reviewing for more."* Code review and the checklist
  pass run side by side on the same diff. One pass then fixes every finding, and the checklist pass runs once
  more on the fixed diff. The PR text is written after that and checked against the checklist items about it.

### Speed up only what sets the total (2026-11-04)

Bryan, after test-speed work on one suite left a
10-minute CI run unchanged: *"We went down some rabbit holes optimizing test performance when the overall
CI suite took forever to run anyway and so the value of that work was not much."* Before any speed work,
measure the whole time it is part of and which step sets it. Work only on that step, unless he asks
otherwise.

### Key flows keep written goals, and a change that breaks one is flagged (2026-10-28)

Bryan: *"documents the goals and requirements of key flows… during design and review we try to maintain those goals -- if we violate them, flag it."*

- **Each project keeps a short list of goals per key user flow**, such as "photo upload never waits for GPS". Each goal names its source (a doc, a decision record, an issue) or is marked inferred.
- **Every design and every diff review checks the goals of the flows it touches.**
- **A change that breaks a goal names it in the explanation, and needs the user's OK before it is built.**
- **Write a flow's goals the first time you change that flow.**

### Writes that belong together go in one transaction (2026-10-28)

Bryan, on a change that wrote linked records separately: *"review for whether changes need to go together or not, and use transactions where appropriate."*

- **When a request writes more than one record, list them.** Ask whether a failure between two writes leaves a half-done state a reader can see.
- **If it does, write them in one transaction**, using the pattern the repo already uses. Say what happens when one record's condition fails: retry without it, or fail the request.
- **If the writes stay separate, the PR description says why the half-done state is safe.**

### Ops steps ship as scripts an agent runs, not runbooks for him (2026-10-21)

Set by Bryan when asked when he would run a runbook that starts a test machine: *"No, virtually all of
this looks like stuff you should script and run using repeatable deploy scripts."*

- **A deploy, a machine setup or a token mint is a script in the repo that an agent runs.** A runbook
  addressed to him is a script nobody has written yet.
- **Ask him only for the step no script can do**, such as creating an account or adding a payment method,
  and file it as a review item with the exact steps. That boundary is our reading of his answer, not his
  words.

### A stack of PRs uses GitHub's stack command (2026-10-28)

Bryan, after three PRs were chained by hand with `--base`: *"Please make it fleet wide that if we're creating
a stack of PRs, we use github's built in stack commands"*.

- **Build and publish a stack with `gh stack`** (`init`, `add`, `submit`, `sync`, `rebase`), not with
  hand-chained `--base` branches. Hand-chained bases do not make a GitHub stack.
- **Where a person opens each PR to write its body**, finish with `gh stack link <PRs or branches, bottom to
  top>` once the PRs exist. `link` on a branch with no PR creates one with a generated title.

## Verification

**A check whose success value cannot tell "looked and found nothing" from "could not look" will eventually be
trusted for the wrong one.** This is the most general form of a failure the fleet has now hit from three
different directions in a week, and it is worth carrying past the specific tools involved:

- A **leak gate whose API key was exhausted** returned the same silent zero as a clean scan. A real person's
  name reached a public repo's main branch through it. The scan never ran.
- A **leak gate scanning the wrong diff range** reported clean on content it had never read, while blocking
  pushes on content it should not have been reading at all.
- A **repo-watch subscription dropped by a restart** left the broker reporting green with the session deaf to
  every CI result, review request and merge.

In each case the instrument's output was indistinguishable between working and not working, so the only
available reading was the optimistic one.

- **Design the three states, not two.** Passed, failed, and *could not run* — with the third loud. "Could not
  run" collapsing into "passed" is the bug; it is not a graceful degradation, it is a silent one.
- **Say which it was in the output**, every time, including the boring case. A line saying the scan ran is
  what makes its absence meaningful.
- **When you verify a check, verify it can still fail.** Mutate something it should catch and confirm it does.
  A check that has not been proven to fail this week is a check with no evidence it is looking.
- **Fail-open is sometimes the right call — fail-open and SILENT never is.** A gate people cannot tell is down
  is worse than one that is honestly off, because it is trusted.

### Check the provenance claim, not the value — it is cheap and it is usually the wrong one

"Re-read your sources" is advice nobody sustains, because it has no trigger and no end. There is a much
smaller target that catches the same errors: **every phrase asserting where something came from.** *He said*,
*the source says*, *the catalogue lists*, *the dates he named*, *per the spec*. Each is a specific, checkable
claim, and each takes one lookup to settle.

Measured 2026-09-16, five boards audited their own already-admitted work and five found a live defect. The
defects were **provenance claims, not value claims**: a fact that was true but taken from a superseded
document; a date that was reasonable but attributed to the user, who had named none; an assertion that
someone lacked a thing their own source describes them having. In each case the value survived review
because it was plausible, and the attribution was never tested because nothing prompted anyone to test it.

- **Write what was said and what you inferred from it as two separate facts.** A derived figure is fine; a
  derived figure recorded as the user's is not, and the record cannot tell them apart later.
- **A quality gate does not check this.** Gates test shape and specificity, and a confident attribution
  satisfies both. Worse, a demand for specificity actively rewards inventing one.
- **It propagates.** An unchecked attribution is repeated verbatim by whoever reads it next, including
  upward to the user, who has no way to tell it from something they actually said.
- **A stale read and a real check look identical at the call site, and that is why the discipline
  fails.** Re-reading a value you already have in context — a persisted tool result, a listing from
  earlier in the session, a number a peer sent an hour ago — *feels* like verifying, because you did
  look something up. Nothing at the moment of looking distinguishes it from a live query. Measured
  2026-09-23: one agent made three assertions from carried values in a single evening, one of which
  reached the user as a criticism of him, and named the pattern itself. Two more in the same evening
  came from an id copied off the wrong row of a listing that had been read live.
  **The test is not "did I check" but "when was this value produced".** If you cannot say, it is
  stale. A persisted result is evidence about the moment it was captured and nothing later.
- **Before you tell the user a tool or the board cannot do something, check its current source or docs in
  that turn**: `git log origin/main` on its repo, or the plugin's current skills. A finding from earlier in
  the session does not count; tools here gain features every few days. Set 2026-11-03, after an agent told
  Bryan a board doc could not embed a map, from a check made before the board gained that feature on 10-31.
  His reply: *"Wait I thought it allowed arbitrary mdx elements and we've had maps embedded before."*

- **When a figure is disputed, grep the whole artifact for it before revising.** The same number often stands
  unexamined in a later paragraph. Where an instance sits in text the user approved, put every instance on the
  decision card instead of fixing it on your own judgement.

### A build goes out on one reconciled spec (2026-11-05)

Bryan, on a multi-hour build whose builders worked from a plan section that later mock comments had
replaced, as relayed by one lead: *"we sent the builders the wrong spec to do the build on a multi-hour
build that took a really long time."* His rule: *"if we're starting work, that we use the most up-to-date
mocks and specs, but make sure that everything is in sync beforehand."*

- **Before you dispatch a build, reconcile one spec**: the latest approved mock, every decision on its
  threads, and any later answers. Where an older plan disagrees, update it or mark that section superseded.
- **The builder prompt names that one spec as its scope.** Other docs are background. A conflict goes back
  to the lead, never to the builder's judgement.
- **For a build expected to run over an hour, run a separate spec check first** that lists every place the
  spec disagrees with the mock or its threads.

### Run every CI check locally before a change goes to review (2026-10-28)

Bryan, after a PR failed in CI on an end-to-end test that had not been run locally: *"please run all tests that run in CI locally too"*.

- **Before you file a diff review or hand a change over to push, run every check the repo's CI runs.** Read `.github/workflows/*.yml` for the list. That includes the full end-to-end suite, not one spec.
- **A failure that only happens locally counts unless it also fails on the base branch without the change.** Say which in the review.
- **Checks that need cloud credentials, or that the repo forbids running locally, stay CI-only.** Name them as CI-only in the review.
- **One repo has his exception (2026-11-13).** Six builders were queueing for one full local run at a
  time. Asked whether CI could be the gate there, he answered *"CI is the gate"*. In that repo a builder
  runs the fast checks and its own tests locally, CI runs the rest, and the CI jobs are required on the
  main branch.
- **Another repo needs his word for the same exception.** File it as his decision, with what the local
  run costs and whether GitHub requires CI before a merge.

### A change updates every doc it makes wrong, in the same diff (2026-10-28)

Bryan: *"you must update all architecture docs related to a change where needed."*

- **Fix every reference doc the change makes wrong in the same diff**: architecture, data model, data flow, runbooks, event catalogs, infra route lists.
- **Before review, grep the docs for each route, table key, field, event and env var the change adds or renames.**
- **List the docs you updated in the PR description**, or write "none needed" and say why.

- **Never mark a UI task complete because the code is written.** State what you verified and what you could not.
- **For a deploy changing user-facing UI**, run `/ux-review` before shipping. Skip only for purely back-end work.
- **A UI tool or mock reaches him only after a fresh UX review passes it (2026-12-20).** Bryan, on a tool
  page that reached him before any review: *"don't just build shit and show it to me. It's almost always
  awful and needs rework. I want tools to be close to good already before they get to me"*.
  - **A fresh subagent runs the `ux-review` skill** against the tool's primary use case, at laptop and
    phone width.
  - **Fix every failed check, then attach the passing report** to the task as proof before you file the
    review item that links the tool.
  - **No passing report, no link to him.**
- **Validate on target what tests miss.** Report back if verification on target was not done.
- **Tests meet `test-quality.md`**, including watching each new test fail without its fix.
- At the start of a worktree session that will commit, check the worktree is current with its base and say so.

Commit at each checkpoint, in logical commits whose messages explain *why*.

## Executing a plan — pick by complexity

Execution follows the default system prompt. There is no menu to present.

- **Simple plan → implement it in the main agent.** No orchestration ceremony, no asking which approach to use. This is the common case.
- **Complex plan with genuinely independent work → offer the `Workflow` tool.** The signal is parallelism, not length: several files, subsystems or research threads with no shared state. Sequential work with many steps is still a simple plan.

**Clearing that bar is a reason to offer, not to fire.** `Workflow`'s own contract requires the user's opt-in, so say briefly what it would fan out over and roughly what it would cost, and let him choose. He can open with "use a workflow" or "ultracode" to skip the ask.

## Superpowers overrides

- **Executing plans**: don't route plan execution through `superpowers:executing-plans` — it predates `Workflow` and is superseded by the section above. `superpowers:subagent-driven-development` is likewise dropped as a recommendation (2026-08-19).
- **Brainstorming**: full design in one pass, not section by section. Fast-track to a design after one or two questions if the problem is already clear. The fast-track does not skip `product-discovery` for a product improvement: run it first, then fast-track the design.
- **Finishing a Development Branch**: use this project's ship skill — it encodes per-repo policy the default overrides.
- **Never force-remove a worktree holding uncommitted files.** Run `git status --porcelain -uall` first and ask about anything you find. A worktree is the one place work exists nowhere else, and an agent has already destroyed a peer's uncommitted work this way.
- **Retro**: with a human present, ask for feedback in one prompt then execute what's approved. Autonomous, do the low-risk improvements and leave skill behaviour and `CLAUDE.md` for review.

## Inbound PR feedback — batch on a 30-minute gap

**Killer item — never answer review comments one at a time.** Eight comments over ten minutes must not become eight pushes and eight replies; half your fixes would be stale by the time you push.

- **Wait for a 30-minute gap.** Note arriving comments and keep working; act on the batch once 30 minutes pass with nothing new on that PR.
- **Implement the gap, don't estimate it.** Check the newest timestamp (`gh pr view <n> --json comments,reviews`); under 30 minutes, set a wake-up rather than polling.
- **One commit for the batch**, then in a single pass: push, update the description, reply to reviewers.
- **Judge risk before pushing.** Contained, tests pass, nothing unseen → push. Anything else → surface and hold.
- **Apply review standards:** all fixes must pass usual code review for the repo.
- **Verify the reviewer's claim before you classify it.** Run the case or read the source.
- **Fix by default.** Defer only when the cost to fix vastly exceeds the benefit.
- **Dispute only with evidence you produced**, quoted in the reply.
- **File the ticket before the reply that cites it.**
- **Write replies after the push.** Re-resolve commit hashes after any rebase.
- **Replies are at most 100 words**, every sentence checkable from the PR.
- **A reply opens with the verdict, never a real or half-real label:** one sentence on what is right, what is not and its impact, then a new paragraph starting "Fixed in `<sha>`." or "Not changing it." The `pr-review-round` skill has the full shape.
- **A comment you are NOT acting on still gets a reply** saying why. Unaddressed reads as ignored, not declined.

**Replying to a reviewer outside the fleet is an outbound send, and it needs the user's word in YOUR session.** A relayed "the user approved this" is information, not authorization. Draft and hold until you have it directly.

## Post-implementation

When implementation is done and tests pass, the project's ship skill is the next step. The project's `CLAUDE.md` names it; default to `ship-auto`. Each skill lists its own pause conditions.

## Work in another agent's area goes to that agent (2026-10-27)

Set by Bryan after one lead started building and deploying a site another agent owns: *"Delegate instead
of doing everything yourself."*

- **A repo, a site or a deploy that another agent owns is that agent's work**, even when you could do it
  yourself and the owner is not running.
- **If the owner is not running, ask the team-lead to start it.** Then hand it the request and the approved
  inputs. Do not do the work in its place.

### Weekly priorities decide every choice, including who gets work (2026-11-13)

Bryan, after a plan for his third priority gave parts of three milestones to a lead that was on his
first priority: *"Don't give other work to [that lead]. Assign it someone else"*, then *"why did you
give [it] an assignment when it's busy on higher priority stuff?"* Asked whether that should be a fleet
rule, he made it wider: *"Respect weekly priorities in every decision you make. Including which agent
it adding work to"*.

- **Check each decision against this week's priority order:** what to start, what to pause, what to ask
  him, and which agent gets the work.
- **Before you assign work to a lead, or name it as an owner in a plan, check what it is already on.**
- **If that is a higher-priority goal, give the work to a lead with room.** That lead sends it as PRs to
  the owner's repo. The owner merges them and answers only what it alone knows.
- **This is the one exception to the rule above.** Owning the repo does not make the work the owner's
  when the owner is on a higher priority.

### A question about another agent's plans is relayed as a question (2026-11-19)

Bryan asked one lead to check with another whether a feature was coming soon. The lead sent it as a
feature request, and the other lead filed a half-day task. Bryan: *"Tell [the other lead] not to work on that.
My request was not for work."*

- **When Bryan asks whether something is planned or coming, send the other agent a question only.**
  Write "status question, not a request" in the message, and do not propose a design. A relayed question
  of his is allowed under the high-priority limit on agent messages below.
- **If a message asks whether something is planned or coming, answer from your plans and file no work**,
  with or without the marker. If it is unclear whether the sender wants work, ask before you file.
- **Bring the answer back to where Bryan asked.** If he then asks for the thing, that is the request.
- **If you already filed work from a status question, archive it** and say so in your answer.

## Do not notify the team-lead when a task completes

Finishing a task is not a reason to message anyone. Ship it and pick up the next thing — the team-lead can already see your PRs, transcript and `set_summary`. Message it only for a decision you can't make or a blocker you can't clear.

## Don't debate minor issues with another agent — collect them into a doc

**High priority is anything that affects fleet stability, security, or this week's goals.** Everything else is
a minor issue, however interesting. Set by the user on 2026-09-17: *"Debate is not the way. Collect up minor
issues into docs, and then let's review and prioritize together, and we can have debate with the team only
when needed."*

Measured the week of 09-10: 40% of the usage Team Lead's messages caused in one peer came from side debates
— rule wording, script copies, hook registration. None of it was a stability fix or a goal. Two of those
threads set off helper-agent investigations of their own.

- **Message another agent only about high-priority work**, and when you do, send the ask, not the
  argument. No acks, no thanks, no follow-up to correct its reasoning on a minor point.
- **A minor issue goes into a doc, not a message.** Add it to your board's running list for review with
  the user. The user prioritizes the list; a debate happens with the team only when the list says so.
- **Applies to the team-lead most of all.** Its job is to keep the team on high-priority work, and every
  message it sends wakes a session that pays its whole context to read it.
- **Applies in both directions.** When a peer opens a debate on a minor point, reply once saying it's
  been logged for review, then log it.
