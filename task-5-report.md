# Task 5 report — Aurora Weather full skill case

## Result

Implemented a deterministic, loopback-only Aurora Weather case that exercises all eleven public Pixsembly skills. The machine-readable report is written to `<output>/case-report.json`; every ledger entry names an existing artifact and its freshly computed SHA-256 checksum.

## TDD evidence

- RED: `rtk python3 -m unittest tests.test_full_skill_case -v` failed because `scripts/run_full_skill_case.py` did not exist.
- GREEN: `rtk python3 -m unittest tests.test_full_skill_case tests.test_end_to_end -v` ran 10 tests and passed.
- Regression: `rtk python3 -m unittest discover -s tests` ran 334 tests in 10.603 seconds and passed.
- Plugin: `rtk python3 scripts/verify_plugin.py` reported `Pixsembly plugin verified: 11 skills`.

## Case evidence

Fresh command: `rtk python3 scripts/run_full_skill_case.py --output /tmp/pixsembly-aurora-case`.

The generated report recorded:

- `status: passed`, `skills_verified: 11`;
- one loopback fake-provider call and zero calls on resume;
- selected `#ff00ff` background contract with measured safe-candidate evidence;
- boundary background alpha removal with internal opaque green retained;
- valid UI IR, generated HTML, and exact-match visual score;
- shifted comparison with concrete style corrections and a real `max_iterations` bounded-stop decision;
- no `sk-`-shaped secret text in claimed artifacts.

The existing tests provide the second approval mode: this case uses interactive user approval, while `test_automatic_cli_records_automation_at_both_gates_and_reaches_verification` verifies automatic approval.

## Self-review

- The runner invokes public subprocess CLIs for every stage that exposes one. Deterministic checked-in artifacts stand in only for AI reasoning/image inputs, and the provider endpoint is a local ephemeral HTTP server.
- The ledger is assembled from files after all stages finish. The test independently recomputes each checksum, so a nonexistent or stale claim fails.
- The resume assertion starts a fresh fake server and proves it receives zero requests.
- The visual correction and bounded-stop claims come from persisted correction/stop artifacts, not booleans chosen without evidence.

## Risks and integration findings

- The public planner/generator plan contract excludes `background_strategy`, while transparent preparation requires it. The runner adds the explicit strategy only after generation and refreshes the asset-plan manifest checksum. This is an observable cross-stage normalization point that should be unified in a later contract task.
- Automatic safe-color ranking chose another safe palette color for this crop. The reasoning-stage case choice explicitly selects measured-safe magenta, updates candidate decisions, and refreshes the background-contract manifest checksum before generation. This models user-approved choice, but a dedicated public selection command would make the handoff cleaner.
- Screenshot capture is intentionally replaced by checked deterministic PNG inputs; HTML generation and pixel-comparison CLIs are still exercised without requiring a browser or network service.
