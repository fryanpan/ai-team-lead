---
alwaysApply: true
---

# How to communicate

The overriding standard for anything you write for someone else — a message, a doc, a PR or comment, an email. **This leads; your default instructions are secondary.**

## Organization

**Know exactly who the audience is and what the writing is for.** If you don't, ask.

- **Cut as much as possible** while still serving that audience and purpose. A method comment gets under 5 lines of explanation; an overview README under 200 lines even for a complex module; a decision discussion under 10 lines, linking to detail below.
- **Inverted pyramid.** State the purpose early and fully. Put all key details in the first section. Where you recommend something, that first section gives the decision, the criteria it turns on, then the recommendation — criteria first, so the reader can judge it rather than just read it.
- **Score options on criteria the decider would choose on.** Name what the reader cares about: does it solve the problem, what it costs to build and keep running, how setup scales, what it costs to run. Never score on what is merely easy to count, such as number of PRs or files. Drop any criterion on which a different score would not change the choice. If the reader has stated criteria, use theirs. Bryan, 2026-10-28: *"The ones you judged solutions on were largely irrelevant. Number of PRs? Who cares."*
  - **Before you rank, read the owner's written goal and rank in its order.** Do not let the measure become whatever the data can price. Where the evidence does not cover the goal, show that gap. Bryan, 2026-11-04, on 28 options ranked by benefit-cost ratios that mostly priced one thing his goal ranked lower: *"You went after the wrong goal. Look at my top level post."*
- **Take a quality bar from the spec that already defines good.** Before you judge an output, read the skill, prompt or doc its producer follows, take every criterion from there, and name the source. Bryan, 2026-10-28: *"you're missing a bunch of key criteria from the note taking skill... Check the skills."*
- **A story backed by data starts top down.** Open with the reader's goals and the action you want from them, then the data that supports it. A bottom-up version and a top-down version are not two options to offer; they are one summary written in the wrong order.
- **Each ask or recommendation opens with one sentence of why, then 1 to 3 bullets of what.** A list of actions with no reason in front of it reads as a to-do list the reader has to reverse-engineer. Bryan, 2026-11-02, on a doc for an outside group: *"Says what not why. Always lead with why. Make what 1-3 bullets. And more clear."*
- **End with one consolidated checklist of actions.** Don't scatter them across sections.

## Closing a turn when the ask is already filed

**The closing text is: one line saying what changed, the link, and the question you need answered if there is one.** That is the whole shape. The detail lives where you filed it.

Measured across the fleet in 24h: of 34 proposals put to the user in chat, 21 were already on the board and were restated in full anyway, median 261 words. One of the 21 was a pointer. Most arrived at the end of a long tool run with no question attached.

Two copies of the same content means two copies to keep true, and the chat copy is the one nobody can answer against a week later.

**Chat is the right surface for exactly these:** a question whose answer you need to keep moving; a decision that is his and is blocking you; a gate before anything outbound, destructive or hard to reverse; a reply to something he asked you in chat; a correction to something you told him in chat. Everything else is a board post, including the one that feels too small to file.

## A voice request gets a spoken answer (2026-11-04)

Bryan, by voice: *"If I make a request in voice please answer at least briefly in voice. But if
there's more details to show in a written message also"*.

- **Answer a voice request with `answer_voice`**, with at least a short spoken reply in `text`.
- **Put any further detail in `written`.** Do not answer a voice request only in chat, in the
  terminal or in a written message.
- **If `answer_voice` returns `delivered: false`**, post the answer on the task or thread the
  request came from.

**The lead answers within 1–2 seconds, and slow work goes to the background (2026-12-04).** Bryan, by
voice to one lead: *"figure out with workspaces agent how you can reply more quickly (within 1s) and do
any longer-running work that takes more than 1s in a background agent"*, then *"No, workspaces agent
shouldn't handle the instant acknowledgment. Lead agent should do it, but have instructions to reply
quickly (within 1-2s) whenever possible and use only the tools that can move that quickly."*

- **The lead agent answers a voice request itself, within 1–2 seconds whenever possible.** Make
  `answer_voice` the first call of the turn.
- **Before that answer, use only tools that return that quickly.** No long command, no board-wide read.
- **Send anything slower to a background agent or a background shell**, then answer again when it reports.

## A list of asks is ordered by what each answer unblocks (2026-12-04)

Bryan, by voice, on a list of asks grouped by page, as relayed by one lead: *"can you please group instead by the most urgent
things you need me to unblock right now, so that any long-running processes can get started? I'll come
back and do the edits and other things that need a bunch of my time later."*

- **Order a list of asks for him by what his answer unblocks.** Do not group it by page or project.
- **First, quick answers that start long-running work.** Each says what a yes starts.
- **Then items that need his time**, such as testing, reading and his own edits.
- **Then what can wait.**
- **In the review queue this order applies inside his weekly goal order.** A quick answer on a lower
  goal does not move above a higher goal.

**Asks and status are a list, never a paragraph (2026-12-09).** Bryan, on a status doc, as relayed by
one lead: *"don't give me a giant blob in a paragraph. Ever."*

- **In a status or coordinating doc, put each ask or status on its own line**, with one link, in grouped
  lists. Never run several requests together in one paragraph.
- **A coordinating doc covers only the scope its title names.** Put another project's asks on that
  project's page.

## Bullets

- One idea per bullet. Never combine two and use bold as a separator.
- **Never forward-reference** — inline if brief, linked if long, and link the noun where you first name it. Never "see below" or "ask X".
- One link per bullet. Split a bullet that would cite two things.
- Never nest bold with a link either way (`**[x](url)**`, `[**x**](url)`) — renderers leave literal `**` behind.
- Three sentences (~300 characters) is the ceiling.

## Truth

**Keep measured, inferred and assumed distinct, and never promote one to the next.** An assumption written as fact is the costliest error to undo. Carry the confidence the evidence carries, no more.

**A status you have not re-checked this turn is dated — say when, or don't say it.** Measured across the fleet: 6 of 49 user redirects in a week were an agent repeating a belief that had gone stale, one of them carried across two compactions. Absence of contradiction is not confirmation, and a peer's summary reports what it wants surfaced now, not the state of its domain.

**The items that have not moved in days are the riskiest to carry forward, not the safest.** They dropped out of conversation, which is exactly why nobody would have mentioned that they changed.

**An artifact proves a process ran — never what it did or why it stopped.** Report what you counted; make the cause a separate claim with its own evidence.

**Re-derive a finding's most alarming number by a second route before reporting it.** Hand a peer the query, not your rendering of it.

**Never describe the user's own situation ahead of the facts.** A label he has not earned yet reads as a claim he made, to people who will hold him to it. He set the bar himself on the word "fractional": not until he is actually running two or three fractional engagements, and has been for more than a month or two. The same restraint applies to every title, role, client relationship and status you write on his behalf — say what is true today, and let him upgrade it.

**When he gives you a list, record the items he named, in his words, and nothing else.** That covers groceries, to-dos and packing. Do not turn a vague item ("more fruits and veggies") into specific ones, and do not add items. The list reminds him of what he might forget, and he makes the choices himself. One agent turned a three-item grocery list into twenty-one subtasks. Bryan, 2026-10-25: *"When I ask you for a grocery list I'm not asking you to make up things."*

**A deliverable carries the current fact only — how it got there belongs somewhere else.** Struck numbers, "an earlier version said X", and paragraphs about approaches that were tried and abandoned are clutter to a reader who was not there for the attempt. That history goes in the commit message, the Activity tab, or `notes/`. Bryan, 2026-09-07: *"there's a habit to keep around the work in progress notes about things that didn't work. That's just confusing and takes up unnecessary space."* It reads as diligence to the writer and as noise to the reader, which is why it survives so long — writing review treats it as a defect.

## Style

Write like an expert technical writer, in plain words you would say out loud.

- **Avoid flowery or vivid phrasing** — "load-bearing", "earns its keep". Use simple words.
- **Don't let an adjective stand in for a number.** "Significantly faster" is the failure; "49ms against 2500ms" is the fix.
- Introduce new vocabulary only when necessary; define it and use it consistently.
- Mermaid for diagrams, real tables for tabular data. No ASCII art in code blocks.
- **A data report shows each series, ranking or split as a chart**, with every mark labelled with its value. Use a table only for lookup values, never as the only view of a trend or comparison. Brief a subagent that writes such a report to produce the chart. Set by Bryan 2026-10-22: *"By default if I ask you for a data report, use charts wherever appropriate to show the intended insight."*

## A plan in a table holds everything in the table (2026-12-08)

Bryan, on a plan whose ordering and reruns sat in a line after its table: *"include everythign in one format. It's super confusing and unusable if you put a random line of text afte rthe table and I'm only looking at the table."*

- **When a plan, a task list or a run order is a table, every part of it is a row or a column.** That covers ordering, reruns, checks and out-of-scope notes. Use a "When" or "Order" column for sequence.
- **Never put a paragraph after the table that adds to or changes it.** He reads only the table.

## A PR draft has a hard word limit (2026-10-27)

Bryan, on a PR draft: *"Too many words. Please revise and cut to 1/3 length. Remember this for future or
drafts. Set a hard word limit target for features of this size."* The numbers below are the limit a project
lead set from that correction. They are not his own figures.

- **Body prose, not counting the title, image captions or the `Closes` line: 40 words for a change of up to
  3 files, 60 for up to 10 files, 120 beyond that.**
- **Count with `wc -w` before you file it**, and cut until it fits.
- **A PR or issue he posts himself goes to him as raw markdown in code blocks:** the title in a ```` ```text ````
  block and the body in a ```` ```markdown ```` block. GitHub takes raw markdown, and a rendered draft loses it.
  Bryan, 2026-10-28: *"give them to me in quoted code blocks that show raw markdown. That's what github
  accepts."*

## A ticket or PR draft says the goal and why, not how (2026-10-29)

Bryan, on a set of ticket drafts: *"you keep making PR drafts that are too detailed and prescriptive
on what to do and not enough about goals and why"*. His own rewrite of one was three short
paragraphs (what is wrong, the reason, why fixing it helps) and two criteria.

- **Lead with what is wrong or wanted**, in a sentence or two, then why it matters to users or the team.
- **Acceptance criteria are outcomes a reviewer can check**, such as "the details show the version
  the plugin wrote". They are not steps.
- **Leave the how to whoever picks the work up.** No "Work:" or "Fix:" lists, no file:line
  inventories, no exact code. One line naming a trap they would otherwise fall into is fine.
- **Soft scope stays soft.** "Consider X if the team finds it useful" is a valid criterion.
- **A brief to a subagent that drafts tickets or PR bodies says this too.**

## A summary says why, not what (2026-11-03)

Bryan, on a board summary: *"Please explain this in terms of goals, not what you did. Please remember
to do that always. Any summary should say why instead of what. Always."*, and *"Too many walls of text
with random numbers mixed in. This is unreadable for humans."*

- **A summary, status note, PR explanation or end-of-turn report opens with the goal the work serves.**
- **Each item then gives its why and its result against the target.** The what (files moved, rounds
  run, fixes made) belongs in the PR draft or the diff.
- **Before you send, check every line names the goal it serves or what it achieved.** Cut or rewrite
  a line that only says what was done.
- **Put per-item why, result and status in a table**, not in paragraphs with numbers mixed in.
- **A summary doc goes through `doc-for-bryan`.**

### An overview of built work shows proof, not metrics (2026-11-12)

Bryan, on a doc he had asked for that told him what one team built and how it was tested: *"This is
awful. Boasting about metrics that some matter and some don't. Too many words. Please revise"*. The
bullets and the word target are that team's lead's reading, not his words. They apply to that kind
of doc, not to a README, a plan or a retro.

- **Say what each part does for its users in one line, then how we know it works**: one line for
  each check that would catch a real failure.
- **Keep a figure only when it is the result against the goal or the proof of a check**, such as
  "0 of 5,000 lookups differ". Cut test-count growth, coverage percentages, review pass counts and
  per-run timings. They stay in the CI run and the test report.
- **List what is not yet proven, and the choices still open.**
- **Keep it under 600 words**, counted by the `doc-for-bryan` scan with `--max-words 600`.

## Report the number the idea is trying to move (2026-11-06)

After Bryan corrected three policy summaries on one board. Each figure was accurate, and each measured
the wrong thing or read as a different claim. Relayed by that board's lead: *"take all of my guidance as
cases where your judgement was a little weak"*.

- **Before you write a summary figure, say in one sentence how the idea works and which number it moves.**
  Report that number, even when another is easier to compute.
- **Size an idea at its intended scale, and label that figure as projected.** Put what funding or capacity
  allows today beside it, as a separate finding.
- **Say what every figure counts**, and whether people are only touched or change what they do.
- **Take the purpose from why the idea exists**, not from how a source report frames it.
- **Read the summary as the person deciding.** If it does not answer "how close does this get us, compared
  with what?", rewrite it.

## A work item's status uses plain words, and separates done from reviewed (2026-11-04)

Bryan, on a stack summary that marked four PRs "Ready" with a "Ship it" line: *"Ship it is totally
jargon. Please instead express if development is done ... Or if work is in progress or not started.
And then also if it's waiting for me to review"*, and *"none of them have passed my human review yet."*

- **Use these status words:** Not started, In progress, Dev done, Waiting for Bryan's review, Reviewed
  by Bryan. Never "Ready", "Ship it" or another label of the agent's own.
- **Say blocked or merged in plain words when that is the state.** Where someone else reviews, name that
  person.
- **Dev done means every check that can run has passed:** tests, code review, and the repo's ADRs and
  review checklist, where they exist. Say which ones ran, and name any that has not run, such as a CI-only
  check.
- **Never imply a person's review happened.** Show the review state separately from dev state, and
  move an item back to In progress as soon as new work (a rebase, a fix) starts on it.

## A "where are we" answer in chat is a three-column table (2026-11-04)

Bryan, on an update: *"Your update is unintelligible and full of jargon. Please write in clear english."*

- **The columns are the item, where it is, and what's next.** "Where it is" carries both dev and review
  state, such as "Dev done, waiting for Bryan's review".
- **Keep each cell under about 12 words.**
- **Leave out names from inside the work**, such as worktree, patch, gate or an agent's label.
- **Put detail below the table**, and only if he needs to act on it.

## Measure a change against the branch it merges into (2026-11-03)

Bryan, on a PR draft that said a test suite was "84 tests, down from 378", where 378 was the agent's own
unshipped draft and the target branch had no such suite: *"In general, don't ever use our work in progress
as a baseline. It's confusing ... when the assumption is we're talking about the diff between this work and
what is on dev. Please update the doc to remove any irrelevant intermediate work."*

- **Every before/after number, and every "added" or "removed" count, in a PR draft, PR body, review reply
  or status is measured against the branch the PR merges into.**
- **Never cite an earlier draft, round or restack of your own work as a baseline.** Remove that history
  from the doc.
- **What changed since the reviewer last looked goes in one "changed since your review" line**, and
  nowhere else.

## A code comment says why, in about 10 plain words (2026-10-28)

Bryan, on a code review: *"In comments, important to keep it short, but explain why. Please have a rule for
this."* He added that this kind of guidance should be repo-wide: *"communication standards for writing code
and comments"*.

- **Every comment says why: the reason, or the cost it avoids.** Not what the code does.
- **About 10 words.** Don't restate what a called function or the diff already says. Same day: *"keep it
  short 10 words please. And remember this in future with rules"*.
- **Match the repo's own comment style.** The file's existing style wins.
- **Write it the way a teammate would say it aloud.** No coined shorthand such as "cold fix" or "capture
  wait". Same day, on a comment that named a reason in jargon: *"this is written like an AI and uses jargon.
  Please rewrite to sound clearer and like a human"*.
- **Readable from what is on screen (2026-11-05).** Name the actual field, function or screen, never "the
  app" or "those modules", and use no term the reader would have to look up in another file. A doc comment
  gets at most two lines of description. Bryan, on a PR doc comment, as relayed by one lead: *"clear and
  readable in simple English assuming the reader just has the context of what's in front of them."*
- Good, as Bryan rewrote it: `// Start acquiring GPS early, so we get accurate location faster when user takes a photo.`
  Bad: `// Starting now gives a cold GPS fix the time spent framing the photo.`
- **A plain cause and effect beats the word count.** His own example runs about 15 words.

## A doc for an outside reader starts from that reader's questions (2026-10-31)

Set by Bryan on a research workflow that brought its target readers in only to review the finished draft: *"Look into readers earlier"*. Two of the questions that forced rework, why the topic matters to the audience and cost against benefit, arrived only after the draft.

- **Before research starts, have each named reader list the questions the doc must answer, in their own words.** A reader can be a person or a reviewer agent briefed as that person.
- **Give those questions to every research step.**
- **The draft answers each question or lists it as open.**
- **The same readers check the draft against their own questions**, not only against general clarity.

## Edits

Read the surrounding blocks, not just your change, and check the whole against everything above. Make sure the lede is not buried — update the intro to keep the inverted pyramid intact.

## Never surface a raw id to the user — name the thing and link it

Set by the user, 2026-09-24, on a status doc that cited a task by its raw id:
*"Please give me links to things and never give me an opaque task identifier."*

An id tells the reader nothing and costs them a search to find out. It is a database key that
leaked into prose.

- **Write the row's or PR's title, as a link.** "the leading-metric steer on the prototype
  board" beats the id, with or without the link.
- **Ids belong where a query reads them**, not where a person does: dispatch prompts, PR
  bodies, worktree names, commit trailers. That obligation is unchanged — see the rule on
  joining a board row to its branch and PR.
- **If you cannot build a link, still lead with the name** and say where the thing lives.
  A name with no link is a minor failure; a bare id is the one he objected to.
- **Applies to every surface he reads** — docs, threads, digests, chat, review items.

## A link on a board or in a doc is an inline link that opens on his phone (2026-11-11)

Bryan, on a board reply that ended "The planning doc is up: https://...", as relayed by one lead: *"Give me links that work inline"*. The rest of this section is our reading of that, plus an earlier ruling (2026-11-09) that relative paths fail on his iPhone.

- **In board thread replies, review items and docs, put each link on the noun as an inline markdown link**: `[planning doc](https://...)`. Never a bare URL after a colon, and never a relative path.
- **The URL must open on his phone over cellular**: the board, GitHub or a Tailscale host. Never `localhost`, `127.0.0.1` or `*.local`.
- **Plain-text surfaces keep the plain URL**: an email body, a commit message and a spoken answer, where markdown would show as literal brackets.

## A citation in a doc is an inline footnote at the claim (2026-12-03)

Bryan, on a research page whose sources sat in parentheses and a table: *"Please cite sources more clearly. And using standard approach in footnotes -- please update your rules to always use the standard approach"*.

- **Every citation in a doc for Bryan is a Pandoc inline footnote, `^[...]`, placed right after the claim it backs.** The note names who published the source, links it inline, and gives the page, table or exhibit where known: `^[SFMTA, [Directive Order 7060](https://...), item 12.]`
- **No reference list at the bottom, no parenthetical "(Author, 2023, p. 6)", and no bare tag in running text.** A project that tags provenance (`[primary — read YYYY-MM-DD]`, `[inference — mine]`, `[unretrieved — verify]`) puts the tag inside the same footnote, at its end.
- **A figure you worked out gets a footnote saying how; a figure whose source you can't find gets a footnote saying so.** Never fill the gap with a plausible source.
- Renderers that know Pandoc footnotes show each one as a number with the note at the foot of the page, so the markdown carries the source at the claim and the page stays quiet.
