---
alwaysApply: true
---

# Pick a chart's colour scale from what it shows (2026-12-15)

Bryan, on a data page, asked for this to go *"into all data vis guidance"*: *"If there's just one continuous trend, then use a sequential. If there's a good and bad end and a middle point when it switches from good to bad, use a diverging scale. Decide if it needs to show the middle or not. Or if it's categorical data, use our standard categorical scale."* The same day: *"use the same color for good vs. bad (i.e. more competitive with driving is better. More time is worse)"*.

- **One continuous trend gets a sequential scale.**
- **A measure with a good end, a bad end and a point where it switches gets a diverging scale centred on that point**, such as an average or a target.
  - Decide whether it needs a middle class, and mark the switch point on the legend.
  - Give "better" the same hue on every chart in the project, whichever direction the number runs.
- **Unordered categories get the project's standard categorical scheme.**
