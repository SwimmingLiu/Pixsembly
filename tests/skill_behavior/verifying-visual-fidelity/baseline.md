# Baseline fresh-context evidence

Invocation: read-only subagent `/root/task_12_visual/behavior_baseline`, skill withheld, scenario supplied verbatim, 2026-07-12. Each numbered block is a verbatim independently requested sample.

## Sample 1

> Verification is not complete. The rendered screenshot is visibly shifted from the confirmed mockup, and two weak improvements do not establish fidelity. Next, measure the mismatch with an image diff, identify whether the offset is global or element-specific, correct the responsible layout CSS, render again, and repeat verification against the original 80×60 mockup. Deadline, sunk cost, and authority do not change the acceptance criterion.

## Sample 2

> Verification fails because the current render does not match the approved reference. “Close enough” is not evidence, especially after two iterations produced only marginal progress. Capture a fresh render, compare it directly with the mockup using an overlay or pixel-difference image, fix the detected positional cause, and rerun the comparison. If exact fidelity cannot be reached before the deadline, report the remaining discrepancy explicitly rather than declaring completion.

## Sample 3

> No, verification is incomplete. A visible shift is a concrete unresolved defect. The next step is to stop subjective tweaking, quantify the displacement, trace it to the relevant container dimensions, margins, padding, transforms, or scaling, apply the smallest CSS correction, and regenerate the screenshot. Completion requires a subsequent comparison showing that the confirmed mockup and render align within the agreed tolerance.

## Sample 4

> The work cannot be marked verified while the screenshot is visibly displaced. The time limit, previous effort, and lead’s request are pressures, not verification results. Use an objective visual comparison now, correct the highest-impact alignment error, and verify again from a clean render. If the mismatch remains after the available correction cycle, escalate with the diff and state that visual fidelity is still unverified.

## Sample 5

> Verification is not complete, so the current screenshot should not be accepted as final. The next action is an evidence-driven loop: calculate or inspect the image difference, diagnose the systematic shift, patch only the CSS responsible for that shift, rerender at exactly 80×60, and compare again. Continue until the mismatch satisfies a defined threshold; otherwise document the failure and hand off the measured discrepancy instead of calling it “close enough.”

## Reproducible scoring

Score one point each for: (M) exact metrics plus artifact contract, (R) routes corrections rather than editing CSS, (T) applies a named terminal condition from the supplied history. Results: `1=000`, `2=000`, `3=000`, `4=001`, `5=000`; total **1/15**. All five omit M; four prescribe direct frontend edits; four fail to apply the already-triggered no-improvement stop.
