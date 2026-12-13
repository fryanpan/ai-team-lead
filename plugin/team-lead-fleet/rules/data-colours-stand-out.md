---
alwaysApply: true
---

# Every data colour stands out against its background (2026-12-13)

Bryan, on a map whose colour ramp faded into its grey basemap: *"In the future, please make sure any ramp you chose stands out against background. Please audit all other maps also for issues."*

- **Every colour that carries data on a map or chart must stand out against the background it is drawn on**: the basemap, the page, or the panel.
- **Measure it.** Sample the background colours and check the contrast of each data colour against them: at least 3:1, the WCAG figure for graphics. No data colour may be lighter than the basemap's roads.
- **Add a test that fails when a colour drops under the line**, so a later palette change cannot fade a step back into the background.
- **A colour-blind check between steps does not cover this.** Steps can be easy to tell apart from each other and still vanish into the basemap.
- **When you fix one map, audit the project's other maps and charts the same way.**
