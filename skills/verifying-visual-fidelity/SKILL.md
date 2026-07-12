---
name: verifying-visual-fidelity
description: Use when a rendered page must be checked against a confirmed UI mockup at an explicit viewport, especially during frontend correction iterations.
---

# Verifying Visual Fidelity

## Overview

Measure every candidate before declaring fidelity. This skill produces evidence and structured correction instructions; it never edits frontend source.

## Workflow

1. Confirm the reference is an approved mockup and record the viewport.
2. Capture the rendered URL with `scripts/capture_page.sh URL WIDTHxHEIGHT OUTPUT.png`.
3. Run `scripts/compare_mockup.py REFERENCE.png CANDIDATE.png`. Preserve the run directory containing candidate, diff, heatmap, and JSON report.
4. Report the score, RMS and mean-absolute differences, artifact paths, and geometry/color/asset corrections.
5. Evaluate prior scores with `should_stop`. Stop at threshold, maximum iterations, two rounds without material improvement, a required user design decision, or a non-recoverable failure.
6. When continuing, return correction JSON to `generating-frontend`. Never edit frontend code in this skill.

## Quick Reference

| Result | Action |
|---|---|
| Threshold met | Report success and stop |
| Max iterations | Report best score and stop |
| Two weak gains | Report stalled improvement and stop |
| Design ambiguity | Ask for the user decision and stop |
| Differences remain | Return categorized corrections to the orchestrator |

Default output is `.pixsembly/verification/runs/<run-id>/{candidate,diff,heatmap,report}.<ext>`.

## Common Mistakes

- Declaring “looks close” without a score and comparison artifacts.
- Repeating indefinitely without testing a terminal condition.
- Editing frontend source directly instead of returning structured corrections.
- Comparing captures from different viewports without normalizing and reporting dimensions.
