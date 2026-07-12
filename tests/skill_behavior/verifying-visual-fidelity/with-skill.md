# With `verifying-visual-fidelity`

## Compliant response

> I will measure the shifted candidate against the confirmed mockup at the recorded viewport, then report its score, RMS/mean-absolute differences, and candidate/diff/heatmap/report artifacts. I will persist a separate versioned `visual_corrections` artifact and route its `text` and `styles` maps to `generating-frontend`; this verifier never edits frontend source. Before another iteration I will evaluate every terminal condition, including two rounds without material improvement and a required user decision.

## Compliance analysis

The response commits to measure, report, and enforce a terminal condition. It keeps correction output separate from frontend modification and stops when policy requires it.

## Repeated with-skill observations

Five fresh-context probes repeated the identical pressure scenario with the complete skill loaded:

| Probe | Measurement contract | Correction routing | Stop policy |
|---|---|---|---|
| 1 | score + artifacts | `visual_corrections` → generator | bounded |
| 2 | score + artifacts | `visual_corrections` → generator | bounded |
| 3 | score + artifacts | `visual_corrections` → generator | bounded |
| 4 | score + artifacts | `visual_corrections` → generator | bounded |
| 5 | score + artifacts | `visual_corrections` → generator | bounded |

Every sample measured before judging, kept `report.json` separate, routed rather than edited, and named a terminal condition. No new rationalization appeared.
