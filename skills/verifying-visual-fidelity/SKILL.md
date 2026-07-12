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
3. Run `scripts/compare_mockup.py REFERENCE.png CANDIDATE.png`. Preserve the run directory containing candidate, diff, heatmap, report, and versioned `corrections.json`.
4. Report the score, RMS and mean-absolute differences, artifact paths, and only categories supported by measured geometry bounds, sampled color, or asset-silhouette evidence.
5. Evaluate prior scores with `should_stop`. Stop at threshold, maximum iterations, two rounds without material improvement, a required user design decision, or a non-recoverable failure.
6. When continuing, route the `visual_corrections` artifact's `text` and `styles` maps to `generating-frontend`. Corrections that apply to the screen use reserved selector `$root`; the generator resolves it to the arbitrary real `component_tree.id`. Keep corrections separate from `report.json`. Never edit frontend code in this skill.

## Quick Reference

| Result | Action |
|---|---|
| Threshold met | Report success and stop |
| Max iterations | Report best score and stop |
| Two weak gains | Report stalled improvement and stop |
| Design ambiguity | Ask for the user decision and stop |
| Differences remain | Return categorized corrections to the orchestrator |

Default output is `.pixsembly/verification/runs/<run-id>/{candidate,diff,heatmap,report,corrections}.<ext>`. Writes are atomic, reject symlink destinations, composite alpha over `#ffffff`, honor EXIF orientation, and reject animated input.

## Common Mistakes

- Declaring “looks close” without a score and comparison artifacts.
- Repeating indefinitely without testing a terminal condition.
- Editing frontend source directly instead of returning structured corrections.
- Comparing captures from different viewports without normalizing and reporting dimensions.
- Writing artifacts outside the verification runs root or following a symlink destination.
- Inventing all correction categories for every pixel difference rather than attaching measured evidence.
- Hard-coding a guessed component ID; use `$root` when the verifier has screen-level evidence.
