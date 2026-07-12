# Task 5 report — authentic Aurora Weather workflow

## Outcome

The Aurora Weather case now invokes public owner commands for all eleven skills. The runner creates only its sentinel, deterministic reasoning inputs, provider-call audit, command ledger, and final derived report; it does not create or rewrite stage manifests, plans, contracts, raw/prepared assets, UI IR, frontend source, screenshots, corrections, or verification decisions.

## Fresh evidence

- RED authenticity gate: `rtk python3 -m unittest tests.test_full_skill_case -v` initially failed because the runner contained `def manifest`, deleted nonempty output, lacked command provenance, rewrote the background contract, injected `background_strategy`, compared the mockup to itself, and invented its stop JSON.
- Contract RED: focused planner/preparer tests failed on missing transparency/risk persistence, missing owner approval manifest, and mandatory runner-injected strategy.
- Contract GREEN: the planner publishes the pending assets gate and carries `needs_transparency`/`material_risks`; preparation derives key-color settings from the checksum-bound contract/raw validation; `--key-color #ff00ff` accepts only measured-safe evidence and publishes the first immutable contract revision.
- Focused regression: `rtk python3 -m unittest tests.test_full_skill_case tests.test_asset_pipeline tests.test_mockup_generation tests.test_ui_ir tests.test_frontend_generation tests.test_visual_fidelity tests.test_orchestrator -v` ran 216 tests in 15.565 seconds, all passing.
- Full regression: `rtk python3 -m unittest discover -s tests` ran 339 tests in 19.223 seconds, all passing.
- Plugin verification: `rtk python3 scripts/verify_plugin.py` reports `Pixsembly plugin verified: 11 skills`.

## Authentic workflow evidence

Run in a new or sentinel-owned directory:

`rtk python3 scripts/run_full_skill_case.py --output /tmp/pixsembly-aurora-case-authentic`

The owner workflow performs these externally visible operations:

1. Design brief/prompt CLIs persist Aurora-only content.
2. The mockup generation CLI calls a loopback fake provider and publishes its pending design manifest; `pixsembly_state.py approve ... --approved-by user` records real interactive approval.
3. Planning init/propose/review/crop persists the plan, material risk, transparency intent, crop, and pending assets manifest; `pixsembly_state.py automatic` records automation approval.
4. Prompt generation selects measured-safe magenta through its public option and publishes prompt/contract checksums. The provider prompt contains `#ff00ff`.
5. Asset generation makes one loopback provider call. A second public resume command makes zero calls. Preparation consumes raw validation and contract evidence, removes boundary magenta, and retains opaque internal green.
6. The Aurora expected candidate is supplied to the extraction CLI with actual mockup/prepared checksums; validation publishes a strict UI IR manifest.
7. Frontend generation publishes static HTML plus checksum-bound frontend evidence.
8. The public capture helper runs installed local Google Chrome at 800×600 against the generated `file://` page. Baseline comparison scores 1.0.
9. A public frontend regeneration applies a real 24px shift; its captured screenshot scores below 1.0 and produces style corrections. The orchestrator returns that exact correction path, which is consumed by another public frontend generation.
10. The verification-loop CLI reads the shifted and corrected persisted reports and records `max_iterations`; it does not accept invented score history.

The independent test recomputes every ledger checksum, validates every stage manifest envelope, verifies each manifest output exists and matches its checksum, inspects both approval actors, checks provider traffic and prompt content, derives alpha/internal-green results from pixels, checks correction semantics/stop provenance, scans all text artifacts for secret-shaped values, and rejects every non-loopback URL in the ledger. Python subprocesses load `tests/fakes/sitecustomize.py`, which denies non-loopback INET sockets; Chrome runs with background networking, component updates, and sync disabled.

## Output safety

The runner rejects symlink outputs and nonempty unowned directories without modifying them. It cleans only a directory containing the exact regular sentinel `.pixsembly-aurora-case-owned`, after resolving and rejecting root-like destinations.

## Remaining risks

- Chrome pixel identity assumes the installed local Chrome rasterizer and Arial metrics used to create the checked reference. The case fixes viewport and device scale; a materially different Chrome/font installation may produce a legitimate visual mismatch rather than silently passing.
- Manifest publication added to UI validation/frontend/verification uses owner-side atomicity patterns less hardened than the existing asset transaction code. All current race/security suites pass, but those new manifests merit dedicated adversarial publication tests in a future hardening task.
