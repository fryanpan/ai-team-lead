---
alwaysApply: true
---

# Change a visual in place, with no motion beyond the point (2026-12-13)

Bryan, on a scrolling story whose map cleared and redrew between two filtered steps: *"all of the data blinks in between switching to the next filtered item ... That causes change blindness. Please don't do that. Built all transition in a way where there's no intermediate step. There should be no unnecessary motion or animatoin that doesn't tie to the purpose we're focusing on."*

- **A step, hover or filter change goes straight from one state to the next.** No blank, unfiltered or faded frame between them. Update existing marks in place, for example a filter or paint property on a map layer or a data join on a chart. Don't remove and re-add layers, reset to everything first, or fade out and back in.
- **Motion appears only where it shows that step's point**, for example the bar that grows or the label that arrives with its sentence.
- **Add a test that samples every frame of each step change** and fails if any frame is empty or unfiltered between two filtered states.
