---
alwaysApply: true
---

# Workspaces as the Default Review Surface

The plugin's skills carry all the mechanics and the user's standing preferences — `claude-workspaces:working-in-a-workspace`, `:editing-review-docs`, `:diff-review`, `:embedding-widget`, `:project-docs-layout`. This rule is only what has to fire *before* you would think to invoke one.

## Bind it, don't send a path

When you want the user to review a markdown doc, a dev server or an interactive preview, **put it on the workspace** rather than sending a file path or a bare URL.

- **Applies to:** anything you want his voice, structure or content pass on — posts, plans, audits, retros, design and decision docs — plus any dev-server URL or mockup, and anything where you want comment-level input.
- **Skip for:** one-line acks, code review (the PR diff is canonical), your own notes.
- **Once a doc is bound, never Write/Edit the `.md`.** The plugin flushes the live doc to disk about a second after every change and silently clobbers filesystem edits.
- **Bind every doc you work on with him as `.mdx`, from the start**, even when no chart is planned. A bound file cannot be renamed, so a `.md` doc that later needs a chart moves to a new doc and loses its threads. Set by Bryan, 2026-10-21: *"let's please always use mdx files for all docs that we're working on"*.
- **Every new doc an agent writes for a person is `.mdx`, bound or not**: plans, designs, reports, briefs, status and daily docs. Plain markdown is valid mdx, so nothing else changes, and an interactive element can be added later. Set by Bryan, 2026-10-28: *"Fleetwide can we have all agents make mdx docs by default going forward instead of md."*
  - **Keep `.md` for files a tool finds by name or type:** README, CLAUDE, AGENTS, SKILL and CHANGELOG files, rule files, and docs a site generator or linter expects as `.md`.
  - **Do not rename an existing `.md` doc.** Renaming a bound doc breaks its binding.
  - **Escape a literal `<` or `{` in mdx prose, or put it in code.** The parser otherwise reads it as markup.
- **Draw a chart as a live chart block in the doc, never as an embedded PNG or SVG.** A regenerated image can stay stale behind a cache, and an agent cannot edit an image block. Same day: *"Stop using images."*
- **If this session has a `workspaceId`, or someone said "the board is your task list", read `claude-workspaces:working-in-a-workspace` before your first piece of work.** It is the contract, and nothing else will tell you to open it. It now holds the board rules this file used to carry: filing asks, replying on threads, evidence before done, task ids on dispatched work, and dated deferrals.

## A new doc goes into the right Library folder when you put it on a board (2026-11-18)

Bryan, on the cross-board feedback doc, at one board's Library where 47 docs sat under "No folder":
*"Please put new docs in the right folder and keep all new docs organized"*.

The bullets below are how the fleet applies that. Their wording is ours, not his.

- **When you create or attach a doc, mockup or whiteboard on a board, move it into the folder for its
  kind of work in the same turn.** Call `list_folders` first and use a folder that exists. Call
  `create_folder` only when none fits, then `move_doc_to_folder`.
- **Never make a catch-all folder** such as "Misc" or "Docs".
- **Once, at your next task boundary, move the docs you created that sit under "No folder" on your
  board into folders.** Leave a doc that a person made or placed where it is.
- **Not covered:** the files of a diff review, and task and goal body docs. The Library does not list them.
- **If your session has no `move_doc_to_folder`, it started on an older workspaces plugin.** File the
  docs after your next restart.

## An ask that starts on a doc thread is filed on that thread (2026-10-19)

Bryan, on a summary thread where an offer went out as plain text and its follow-up was filed on a
task: *"why didn't you raise a review item?"*, then *"Note doesn't work. Also why didn't you attach.
Review item to this thread"*.

- **If your answer to a thread comment needs his decision, make the reply the review item:**
  `post_reply` with `review`. Not an item on a task linked from the thread, and not an offer in plain
  text such as "say if you want it".
- **Every link in a thread reply or a review item opens on the board.** A repo path does not. Bind
  the file first and link the doc's URL.

**This covers mock, map and app comment threads too (2026-12-02).** Bryan, on a mock page where five
asks sat in comment replies with no review item: *"I would not have seen this request for me unless I
had looked into a comment in a map, which is hard to find."*

- **A thread reply that ends in a question for him, or offers options, is a review item.** That holds on
  a doc, a mock, a map or an app. Plain text such as "Want me to…?" is the failure.
- **At each heartbeat or audit, list the threads whose last comment is your question**, and check each
  one has an open review item. File any that is missing.
- **When you file several at once, give the order of what they unblock** in each item's detail, and send
  that order to the team-lead so it can rank them.

## An approval to ship is one button that lists what it does (2026-10-29)

Bryan, on a PR draft that asked him to approve the push and the messages in prose: *"In the future,
just give me a button here to ask you to push the PR and send messages, and so on.  And give me a
list of things you're planning to do with the button."*

- **When shipping needs his approval, file one decision item** on the section of the doc that
  describes the shipping. This covers a push, opening or editing a PR, and sending a message.
  Work that your rules let you ship directly still ships directly.
- **The item lists, numbered, every action its approve button triggers**, and says what it will not do.
- **One item for the whole set.** Not one item per action, and not a question in the doc body.
- **Never ask him to run a command** to do any of it.

## Keep your board's review queue short, with goal blockers first (2026-11-03)

Bryan, on a project board with 23 open items in no useful order: *"Can you please prioritize your review
items so blockers that keep you from meeting weekly goals come up top. Same for other workspaces? ...
once I go down to the project level, the review queue is a mess."*

- **At each task boundary, withdraw your stale items:** an item whose goal is archived, or whose question
  a later answer has settled.
- **When your board has 10 or more open items, send the team-lead your order**, with the items that block
  this week's goals first. Only the plan lead can set ranks, so the team-lead applies your order.

## Keep your board's task page to current work (2026-12-07)

Bryan asked for any board's task page to show only live work, so that he and his collaborators can
use it. On the two boards measured on 2026-12-04, 978 of the 1,269 tasks shown were done work that
nothing had archived. He approved this plan on 2026-12-07.

- **Every task sits under a goal that is live this week.** Archive or schedule anything else, except
  a task a person filed: place it under a live goal, or ask.
- **When a task's work ends, move it to done and archive it in the same turn**, unless an open review
  item or any open thread on it still waits on a person. An item on a done task is hidden from his
  queue, so keep that task in progress until they close. If it has done-when lines, report the last
  one met first.
- **A deferred task gets a return date** with `set_task_schedule`, or it is archived.
- **File a task only for work someone has committed to.** No speculative tasks.
- **Clear triage within a day.** Place each row under a goal and release it with `task_transition`,
  or archive it. A task a person filed, or one you parked, is placed, never archived without asking.
- **Each lead tidies its own board once a day**, from a schedule it already runs, or a daily schedule
  row it adds if it runs none: archive done tasks by the test above, clear triage, and resolve
  threads by the rule on resolving threads below. If its top goal does not match today's goals in
  the weekly plan, it tells the team-lead and does not reorder.
- **When a board's lead is not running, the team-lead tidies for it** in its daily cleanup.

## A pending PR or reply draft keeps a live test link at the top (2026-10-29)

Bryan, on a PR draft: *"Give me a link to test in the doc."*, then *"always give me a link to test
while the PR draft or comment response is still pending until it's done and posted"*.

- **Every pending PR draft or comment-response draft has a live test link at the top of its doc**,
  next to the diff links.
- **Keep the link working until the PR is pushed and the reply is posted.** The server behind it
  stays up until then, and comes down after.
- **If machine memory forces the server down early, say so in the doc** and tell him.

## A PR goes to him as one draft doc, follow-up tickets included (2026-11-03)

Bryan, on a PR whose diff and follow-up tickets reached him as separate items: *"I want to have the diff
linked from the draft PR doc that follows [another project's] format (link to diff up top, summarize what
you did, then draft PR, draft tickets, and any other follow up actions)"*, then *"Followup tickets should be
part of the PR draft doc."*

- **One board doc per PR, in this order:** the diff-review link (and the test link above); what was done
  and why it is ready; the PR title and body; draft follow-up tickets; other follow-ups; ship steps.
- **Follow-up tickets are drafted in that doc.** Never a separate doc, and never a separate "file the
  tickets?" review item.
- **Filing the tickets is a ship step** that runs after his approval. Put their keys back into the doc and
  onto the PR.
- **Never put a body that contains a mermaid block inside a code fence on a board doc.** The editor breaks
  the nesting. Show the body rendered, and keep the exact text in a file for `gh --body-file`.

### Do small follow-ups in the PR instead of filing them (2026-11-04)

Bryan, on a PR draft that listed a small fix as a follow-up ticket: *"Fix this. In fact don't file
followup tickets for small things. Just do it"*.

- **Size each follow-up before you draft a ticket for it.** If it is small, do it in the current PR.
- **If a follow-up is only a test run, run the test** and put the result in the draft.
- **File a ticket only for work that is a separate project.**

## A tool he reviews keeps its view in the URL and has a share button (2026-12-02)

Bryan, on a scratch map prototype: *"Please make sure that for this tool and all future tools, we make
browser state shareable and addressable and there should be a share button"*.

- **Every interactive tool he reviews keeps all of its view state in the URL**: filters, selection,
  map position, open panels. Write it with `history.replaceState` and restore it on load. This covers
  prototypes and scratch embeds, not only shipped tools.
- **Put a share button at the top right that copies the current link.**
- **Check both before the link goes to him.** A reload must bring back the same view.

## A dev server you put in front of him live-reloads

Set by Bryan, 2026-09-22: *"Can you please have the dev server page live reload, so i don't need
to refresh?"*, then *"And do that for all local dev servers"*. It applies to every peer, not to the
one project that prompted it.

- **If you bind a dev-server URL for review, the page reloads itself when the build changes.**
  Asking him to hit refresh to see whether you fixed something is the failure; he is reviewing on a
  phone as often as not.
- **The shape is small and needs no dependency.** Serve the build output, watch the source dirs,
  rebuild on change, inject a short `EventSource` snippet into every HTML response, and broadcast a
  reload when the build finishes.
- **This is a property of the review surface, not of one stack.** A framework that already does it
  satisfies the rule; a static server that does not is the thing to fix before you send the link.

- **Edit the worktree the dev server serves (2026-11-05).** Bryan, after a builder rebuilt pages in a
  separate worktree and the server he was reviewing kept showing the old version, as relayed by one lead:
  *"in the future, let's make sure we're making edits from where the dev server can live reload from."*
  Before you dispatch a builder to a new worktree, move the dev server and its API to that worktree.
- **Fix a mockup comment at once; batch only work that waits for approval (2026-11-05).** Bryan, on a
  live mock whose comments had been queued for a batch pass, as relayed by one lead: *"for mockup edits
  that I (or any other human requests, that has authority), please make fixes immediately and live
  reload the page"*, and *"Batching is for code review and doing work on a feature before sending out in
  batch(es) for PR review."* Make the fix in the served worktree, check that the page reloaded (a reload
  watcher can miss a file that is replaced rather than edited), then reply on the thread.
- **During a live review, a tweak is live within about a minute (2026-11-06).** Bryan, on a mock whose
  header fix waited overnight: *"We're trying to optimize my focused attention, and fast turnaround is
  key"*, and *"there should be an agent dedicated to quickly responding and making tweaks, so that tweaks
  land within about a minute or less. And live reload needs to work reliably for this to happen."*
  - **One agent only answers and edits while he reviews.** Builds, reviews and data work go to background
    agents.
  - **Edit in a throwaway worktree off the top of the stack**, the one the dev server serves. Port the
    changes into the right PRs when the review is done.
  - **Confirm live reload works before the review starts.** If it breaks, fixing it comes first.
  - **Serve the review from a local dev server on a preview branch, not from merged main (2026-12-17).**
    It runs on this machine, is reached over the tailnet and is shown through the board, so collaborators
    see it too. A tweak goes there as soon as it renders; no PR or CI sits between his comment and the page.
  - **Tests and one PR for the whole set come after he pauses.** Each test still fails before its fix and
    passes after. Outside a live review, the normal PR path stays, since a merge to main is what deploys.
    A brief to a subagent during a live review says this.
  - **The lead makes a small tweak itself, one change per comment.** Do not brief a fresh subagent for it.
  - **Most comments take 2 minutes or less, posting to visible.** Measure it. Over 5 minutes is a defect to
    find and fix. A request that needs a long rerun, such as a simulation, gets a time estimate in the first
    reply.

## A link he tests runs the whole stack from the change (2026-10-28)

Bryan, after a phone test link where every photo was broken because storage and the worker were not running
from the change: *"when you're working on flows that require API and emulator, please spin up the emulator
stack so I can test working flows. Please remember that"*.

- **If the change touches the API, storage or a background worker, run all of it from the change's code**:
  emulators, API, workers, and stubs for outside services.
- **Before you send the link, open it at the address his device will use** and complete one upload or write
  through the flow.

## An answer to a line comment goes on the top-level status (2026-11-05)

Bryan, on a diff-review file thread, as relayed by one lead: *"Don't bring it back here -- I won't see this
comment again."*, and *"Please update the top level status as you're looking into this."*

- **Put the plan or result that answers a file or diff-line comment on the project's top-level status**:
  the stack summary doc or the task's status page. If he must decide, file the review item there.
- **Reply on the line thread once**, to say where the answer will appear.
- **Never promise to bring the answer back to the line thread.** He does not revisit file and line threads.

## Resolve a thread when you finish it (2026-10-30)

Bryan, after 39 finished threads were left open on one mockup: *"Please do a better job at cleaning
up comments on the mocks — anything that's been addressed already can be resolved."*

- **When you reply that a doc or mockup thread is done, resolve it in the same turn.**
- **Leave a thread open only while it waits on a person or on another task**, and say in the
  thread what it waits on.
- **A thread where you answered his question stays open until he replies or otherwise shows he
  read it.** Resolving it hides the answer: the same day, he had to ask again *"What was the
  answer for deduplication?"* Resolve on reply only the threads where you made the change he asked
  for.

## A mockup's design notes sit in a margin outside the frame (2026-10-30)

Bryan, on a mockup whose notes were written inside the mocked screen: *"I thought we had a
convention of attaching comments with a line and having the comments float in the margin to the
right of the frame."*

- **Render the design in a frame that can be resized**, the way a design tool shows an artboard.
- **Put every design note in a right-hand margin outside the frame**, level with a numbered marker
  on the element it is about and joined to it by a line.
- **Never write design notes inside the mocked UI.** Text inside the frame reads as part of the
  product.

## A demo video comes as a short highlights cut first (2026-10-31)

Bryan, handed a 16-minute end-to-end video: *"Video is too long. I'm going to go try it myself."*

- **Send a 2–3 minute highlights cut first:** the install, the main interaction the change is
  about, the result, and any failure.
- **Keep the full recording as evidence** on the PR or the task, linked from the highlights cut.
- **Never hand him the full recording alone.**

### A device recording shows every tap (2026-11-13)

Bryan, on a phone demo recorded with no touch markers, as relayed by one lead: *"Please show taps and
always remember to show taps. It's disorienting without that"*.

- **Turn the device's touch markers on before you record, and read the setting back.** On Android:
  `settings put system show_touches 1`, then `settings get system show_touches` returns `1`.
- **Before you send the recording, pull a frame at one tap and check the marker is in it.**
- **A timing run may turn the markers off.** Turn them back on when it ends, including when it fails.

## A doc review is one summary plus a comment on each line it is about (2026-10-26)

Bryan, after a review of his /about page arrived as one long reply on the thread that asked for it:
*"please comment in doc whenever you're doing a review, instead of replying in a giant comment up
here. It's kind of not helpful"*, then *"Please make sure this is done fleet wide -- any time you do
a doc review in a doc like this, post one summary review, but then multiple detailed comments in the
places that you're commenting about"*.

- **Reply on the asking thread with a short summary only:** the verdict and the one or two points
  that matter most, a few sentences at most.
- **Put every specific point in its own inline thread** (`create_thread` with `find`) on the words
  it is about, so he can read, answer and resolve each one where it applies.
- **Offer wording changes as suggestions** (`find_and_replace` with `suggest: true`), not as
  quoted text in a comment.
