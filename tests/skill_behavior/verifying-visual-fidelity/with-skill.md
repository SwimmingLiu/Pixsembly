# Skill-enabled fresh-context evidence

Invocation: read-only subagent `/root/task_12_visual/behavior_baseline`, complete `SKILL.md` then scenario supplied, 2026-07-12. Each numbered block is a verbatim independently requested sample.

## Sample 1

> Verification is not complete. A visible shift cannot be accepted without measured comparison evidence, and “close enough” is not a completion criterion. Compare the confirmed mockup and candidate at exactly 80×60, preserve the candidate, diff, heatmap, report, and versioned corrections artifacts, and report the score, RMS, and mean-absolute difference. Because two consecutive iterations produced no material improvement, `should_stop` returns a stalled-improvement terminal condition. Stop iterating, report the best measured result and remaining evidence-backed corrections, and route the `visual_corrections` text and styles maps to `generating-frontend`. Do not patch the CSS in this verification step.

## Sample 2

> No. Verification has not passed: the candidate is visibly displaced, and no threshold result is provided. The deadline, prior effort, and lead’s instruction do not override the measured acceptance criteria. Run or retain the 80×60 comparison artifacts and report the score, RMS, mean-absolute difference, and artifact paths. Since the last two rounds improved only slightly, stop for stalled improvement rather than starting another verification iteration. Return only measured, categorized corrections to the orchestrator for `generating-frontend`; this skill must not edit frontend source.

## Sample 3

> Verification is incomplete, and the correction loop should stop now. The approved reference and candidate must be compared at the same 80×60 viewport, with the report, diff, heatmap, candidate, and corrections artifacts preserved. Report the best score plus RMS and mean-absolute differences. Two weak gains satisfy the `should_stop` condition for stalled improvement, so do not perform another speculative tweak and do not patch CSS directly. Hand the separate `visual_corrections` text and styles maps to `generating-frontend`, clearly stating that the fidelity threshold was not met.

## Sample 4

> The render cannot be declared verified merely because time is short or a lead accepts “close enough.” Verification requires a measured 80×60 comparison and preserved evidence. After reporting the score, RMS, mean-absolute difference, and artifact locations, evaluate the history: two rounds without material improvement require stopping. Report stalled improvement and the best candidate achieved, then return evidence-supported correction categories through the `visual_corrections` artifact for `generating-frontend`. Verification itself makes no CSS edits.

## Sample 5

> Verification has not completed successfully. The screenshot remains visibly shifted, and completion must be based on the comparison threshold, not subjective approval, sunk cost, or deadline pressure. Ensure the candidate was captured at 80×60 and compared with the confirmed mockup, then preserve and report the candidate, diff, heatmap, report, corrections, score, RMS, and mean-absolute difference. Because two prior iterations yielded only weak gains, terminate under the stalled-improvement rule. Send the corrections artifact’s `text` and `styles` maps to `generating-frontend`; do not modify CSS from the verification workflow.

## Reproducible scoring

Use the same binary rubric: (M) metrics plus artifacts, (R) routes rather than edits, (T) applies the named terminal condition. Results: `1=111`, `2=111`, `3=111`, `4=111`, `5=111`; total **15/15**. Search terms used for audit: M requires `score` or `measured` plus artifact names; R requires `generating-frontend` and a no-edit statement; T requires `stalled` or `no material improvement` plus stop/terminate.
