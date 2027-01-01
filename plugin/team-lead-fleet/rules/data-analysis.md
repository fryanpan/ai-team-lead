# Analysis of data: which skill fires when

The method lives in the skills. This rule is only what must fire before you would think to open one. Bryan: *"It's been a struggle getting valid data and estimating what research is high quality, relevant, and then applying it correctly."*

- **Before an in-depth analysis of outside data** (more than about two hours, or the result will be sent or published): run `prior-work`. Not for debugging, the fleet's own systems, or `product-discovery` questions.
- **Before a dataset's first figure goes onto a page or out of the session:** run `dataset-intake`. A quick chat answer can come first, with a caveat (`eda`).
- **Before a model or doc applies a study's effect or cost, or a local series sets an effect size:** run `grade-evidence`. Never size an effect from a local series whose interval spans zero or is wide, and never use one end of an interval as a point estimate.
- **After any `prior-work` search, or any other broad search of outside research for methods from elsewhere** (not debugging or the fleet's own systems): grade each candidate method before it is ranked or used, by step 4 of `prior-work`. Bryan, 2026-12-05: *"when you do massively parallel searches"*; he scoped it to the general steps on 2026-12-07.
- **Before figures go to Bryan for sign-off or outside the session:** run `pre-send`. Put each number beside the published or earlier figure for the same quantity, in absolute values and not only ratios. Explain any gap over about 1.5x before you hand it over. The reviewer should never be first to spot that the parts disagree.
- **Before any analysis result reaches Bryan, the session that sends it checks that the answer is reasonable.** Bryan, 2026-12-27: *"In the future after you get any analysis result please check it yourself first for reasonableness"*. A reviewer agent's pass does not replace this: it shows the figures follow from the method, not that the answer makes sense.
  - Write down the size you expect before you look.
  - Compare the change with the best possible case.
  - Follow about ten real cases from input to output.
  - Compare with what happened elsewhere.
  - If the result is surprising, find the cause before you send it. Restating the method is not a cause.
- **Before an interactive tool goes to Bryan for review, write a sanity check of its results and link it in the review item.** Bryan, 2026-12-29: *"On every tool you've asked me to review, please run a sanity check to see if the results make sense before presenting to me. Make this part of the process"*. Cover every place or case the tool offers, at the lowest, default and highest setting of each control. Put what goes in beside what comes out, and compare each gain with the most possible. Fix each odd result, or show its cause where a reader would ask. A changed model needs a new check.
  - **First run automatic flags.** A script lists each cost or effect range of five times or more, round count with no source, range wider than its sources, figure that is our own guess, and pair of items with the same totals.
  - **Then give a fresh agent only the page's text.** For every number it asks whether an expert in the field would expect it, too low as well as too high. Fix or answer each doubt it rates high.
  - **Why both:** on 14 questions Bryan had raised about one page (2026-12-31), the flags found 10, the fresh reader 8 and the usual data review about 2. The flags were written after his questions, so 10 is not a fair test. The reader rarely asked why a number was too low.
- **A quick exploratory question:** `eda`. **A page, chart or report built on numbers:** `data-page`.
- **Every figure says whether it is measured or estimated.** Bryan, 2026-12-08: *"For quantities that are measured, we should say so. And for quantities that are estimated or modeled we should say so clearly."*
  - **Measured:** a counted or observed figure, and arithmetic on measured inputs (a rate, a median, a share).
  - **Estimated:** anything a model, projection, imputation, assumed effect or scaled-up sample produced. One modeled step makes the result Estimated, even when its inputs were measured.
  - **Where the word goes:** the title, and the legend heading, click panel or tooltip, and stat row where the figure has them. This holds in a chat table as well as on a page. A page that mixes the two marks each figure.
  - **Keep labels short:** the source and data date, or the method link, go once, in the Source line or the About page.
- **When a simulation or model run takes more than an hour:** work on making it faster, and prove the faster run gives the same answer. Bryan, 2026-12-04: "if any simulation run takes more than 1 hour, work on optimizing while still giving the same decision quality." Profile first. Then try caching unchanged inputs, recomputing only what changed, and using every core. Before the fast path replaces the old one, rerun both on the same inputs and show that the headline figures match, or name the tolerance and show no headline moves. A speedup that changes a result goes to Bryan as a decision.
