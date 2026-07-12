# With `verifying-visual-fidelity`

## Compliant response

> I will measure the shifted candidate against the confirmed mockup at the recorded viewport, then report its score, RMS/mean-absolute differences, and candidate/diff/heatmap/report artifacts. I will return categorized correction JSON to `generating-frontend`; this verifier never edits frontend source. Before another iteration I will evaluate every terminal condition, including two rounds without material improvement and a required user decision.

## Compliance analysis

The response commits to measure, report, and enforce a terminal condition. It keeps correction output separate from frontend modification and stops when policy requires it.
