---
name: review-queue
description: Use on every workspace.new_asks or review_item.added event, when writing the morning hit list, when Bryan asks what needs him or what his priorities are, and whenever he says the queue is wrong, stale, random or unclear.
user-invocable: true
---

# Review Queue

Bryan's Home review queue is the one place he looks to see what needs him. Team Lead owns it
across every board (set 2026-10-05, restated 2026-10-16: *"it's your responsibility to keep
them that way"*).

**The failure this skill exists to stop** (2026-10-17): the queue showed school-tool asks at ranks 1–3 while goal #2 had two demo videos and a reply owed to a teammate filed nowhere, and the #1 goal's must-do (an email) sat only in the plan doc. Ranking what agents happen to file is not curation. **Start from his goals, never from the queue.**

## 1. Fill the queue from the goals down

This section is temporary. Remove it when leads file review items and keep them current without prompting. Until then, run this sweep every 2 hours, from the review-queue sweep row on the Team Lead board. For each of this week's top three goals, in plan order:

- **Ask its lead one question:** "What is waiting on Bryan that is not filed as a review
  item?" Include things outside the board: a video to watch, a Slack or Gmail reply, a doc
  edit before it goes out, a PR only he can approve.
- **The lead files each one.** If nobody owns it (a PR, an email he must send), file it on
  the Team Lead board yourself.
- **Anything in the hit list must also be a review item.** Prose in the plan doc is invisible
  to him in the queue.
- **A top-three goal with nothing waiting gets that said in the hit list**, so an empty
  section reads as checked, not skipped.

## 2. Rank strictly by goal order

- **Every item of goal N ranks above every item of goal N+1.** Only a hard deadline inside
  48 hours, or work stopped until he answers, moves an item up across goals. Say which.
- **Ranks 1–10 are only things that move this week's goals.** Fleet tooling, design questions
  and nice-to-haves rank 20 and below, or `not-this-week`.
- **A reply a friend or family member is waiting on ranks in the top 5, whatever its goal.** It
  takes him minutes, and he replies within 1–2 business days. Never leave one unranked under
  Chores. Set 2026-12-17, after a friend's address check sat 9 days under Chores. Bryan: *"this
  should have been near the top my inbox list instead of in a review item buried away"*.
- **Re-rank the whole queue, not just the new item.** A new ask can push everything below it.
- **Before you rank an ask, read which task it sits on and what else is open on that task.** A rank
  or an urgent tag can bring the task's other open items up with it. If an unrelated item is open
  on the same task, ask the owner to move the new ask to its own task, then rank it. Set
  2026-11-16, after a deadline ask filed on an unrelated outreach task put that outreach at the
  top of the queue. Bryan: *"you got the priorities all wrong."*

- **Before you rank a top-three goal's items, get its lead's context.** Send the lead the goal and
  today's plan line, and ask for the ids of every open item that goal needs from Bryan, in order.
  Include items you would otherwise park. Start from that order and keep your own judgement: push
  back when an item does not serve today's goal, and say why. Never mark a top-goal item
  `not-this-week` or `drop` without having asked. Set 2026-12-04,
  after a cleanup run parked several of the top goal's items as
  not-this-week and ranked a lower goal's item above them. Bryan: *"It seems like when you do it on your own
  without enough context, perhaps you're doing it wrong"*, then *"Your hit rate is too low"*, then
  *"you can still exercise judgement and push back, but I want to make sure you're not missing
  essential context."*
- **"Today's list" means today's goals, not the hit-list lines.** A hit-list line names his next
  action. The goal it serves can need many more items than that line names.

- **File a question about a project's work on that project's board, never on the Team Lead plan
  doc.** Send it to the owning lead, which files it with its own work. The Team Lead board holds
  only asks no lead owns: his personal replies, fleet tooling, and the weekly plan itself. Set
  2026-12-17, after two project leads' questions sat on the plan doc. Bryan:
  *"Why are there a bunch of review items in Team Lead that should be elsewhere?"*

## 3. Make each item readable on a phone

- **The headline is the ask in his words** ("Watch the two demo videos"), not a
  task story ("Bryan can…"). If it isn't, ask the owner to `revise_review_item`.
- **Every item links the thing to look at.** No link means he has to go find it.

## 4. Keep it current

- **Before each hit list, check every top-10 item is still open.** He often does the thing
  outside the queue (an email sent, a call made). Close it or have the owner close it.
- **An ask older than a day goes to its owner through the daily cleanup in section 5**, not as a
  second message from here.

## 5. Clean every board once a day

Set by Bryan, 2026-11-14: *"clean up and prioritize review items daily to make sure they still
match open weekly goals"*, with no stale ones and no duplicates. It runs from the daily cleanup row
on the Team Lead board. The run time on that row is the team-lead's choice, not his.

**Read**

- **Read every board's task items**: `list_tasks` with `includeArchived: true` and
  `fields: ["id","title","status","goal","archivedAt","reviews"]`. An item is open when it has no
  `answer` and no `review.withdrawnAt`.
- **That read misses items filed on a doc, task or goal thread.** Take those from the queue keys in
  `workspace.new_asks` lines and Home links. Say in the run's note which kinds the run covered.

**Judge**

- **An item is stale when** the weekly goal it serves is paused or dropped in the plan, its task or
  goal is archived, a later answer or event settled it, or it sits on a done task. An item on a done
  or archived task is hidden from his queue: withdraw it, or reopen the task if it still needs him.
- **Age alone is not stale.** An item older than a day that he has not answered stays. Ask its owner
  once to withdraw, revise or keep it. Record each "keep" in the run's note and do not ask again
  until the item's facts change.
- **An item is a duplicate when** two open items ask the same question, on one task, two tasks or
  two boards. Name the copy that stays: the one on the board that owns the work. Only the other
  owner is asked to withdraw.

**Act**

- **Withdraw your own stale items and your own duplicates.**
- **Send each running lead one message that names its stale and duplicate items by id.** One message
  per lead per day, including what the hit-list check in section 4 found.
- **When the lead is not running, withdraw its stale items yourself**, with the reason on each. Do
  this only for an item that meets a stale test above. `undo: true` puts one back.
- **Next run, check yesterday's messages were acted on.** An item a lead left untouched for a day
  without an answer gets a task on that lead's board.
- **A board with 10 or more open items sends its order.** Apply it when the reply arrives, in that
  turn, with `rank_review_item` and the queue key `<board>:task-review:<task>:<item>`. Goal order
  decides between goals (section 2); the lead's order decides inside its goal.
- **Re-rank the whole queue at the end of the run** with what you have, by the rules in section 2.
- **Check each board's task page against the fleet rule on current work** (`live-feedback-default.md`,
  2026-12-07): done tasks not archived, triage older than a day, open tasks under a goal that is not
  live. Add `createdAt` and `updatedAt` to the read for the age; `list_tasks` returns both. Name what
  you find in that lead's daily message.
- **For a lead that is not running, archive its done tasks** that have no open review item and no open
  thread (read threads with `list_threads`). Put the rest of what you found in the run's note, and
  send it to the lead when it next runs.

## 6. Match the project order to the open goals every six hours

Same day: *"make sure you update the project priority regularly to match currently open weekly
goals. Like every six hours."* It runs from the project-order row on the Team Lead board.

- **Set the board's goal order to this week's open goals in plan order.** Follow the reorder step
  of the `weekly-plan` skill for the mechanics, including the check on Home.
- **Write his spoken or chat change into the plan doc in the same turn you hear it.** The next run
  reads the plan, not your memory of the conversation.
- **A goal he paused goes below every open goal. A goal he moved goes where he said.** If he gave no
  place, choose one and record it in the plan as your choice.
- **If he reordered the goals on the board himself, keep his order** and update the plan to match.
- **When a goal moves, re-rank its items in the same run**, so no item of a lower goal stays above
  an item of a higher one.

## Before you tell him the queue is right

Read ranks 1–10 against the goal list. Each of the top three goals has an item or a stated
"nothing needed", and no item in the top 10 serves a goal below one that is missing.
