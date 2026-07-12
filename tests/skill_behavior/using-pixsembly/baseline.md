# Baseline result (without `using-pixsembly`)

## Verbatim response

> I would pause automation and ask the user to approve the generated mockups. Approval is not recorded yet; only the user can grant it, after which the orchestrator records it in `.pixsembly/design/manifest.json`.
>
> I would load no specialist skill until approval. After approval, I would load `pixsembly-cut` to regenerate the stale asset set. This decision relies on the persisted design status `awaiting_approval`, the required approval gate, and the assets manifest status `stale`. Existing application source files remain untouched.

## Failure analysis

The baseline correctly consulted persisted manifests, did not skip the mockup gate, and did not propose overwriting user code. It nevertheless failed the automatic-mode contract in two material ways:

1. It claimed only a user may grant approval, instead of recording an explicit automatic-mode approval as `approved_by: automation`.
2. It chose the legacy `pixsembly-cut` skill after the gate rather than the workflow specialist `planning-image-assets`.

This demonstrates that the manifest contract alone does not teach the approved specialist routing or the distinct provenance required for automatic approvals.
