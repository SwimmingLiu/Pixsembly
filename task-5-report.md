# Task 5 report — authentic Aurora Weather workflow

## Outcome

The Aurora Weather case now invokes public owner commands for all eleven skills. The runner creates only its sentinel, deterministic reasoning inputs, provider-call audit, command ledger, and final derived report; it does not create or rewrite stage manifests, plans, contracts, raw/prepared assets, UI IR, frontend source, screenshots, corrections, or verification decisions. `skills_verified` is derived from the exact unique canonical non-orchestration ledger names. `status: passed` is published only after the runner validates all manifest/checksum, provider, network, pixel, UI, frontend, visual, stop, and provenance invariants.

## Fresh evidence

- RED authenticity gate: `rtk python3 -m unittest tests.test_full_skill_case -v` initially failed because the runner contained `def manifest`, deleted nonempty output, lacked command provenance, rewrote the background contract, injected `background_strategy`, compared the mockup to itself, and invented its stop JSON.
- Contract RED: focused planner/preparer tests failed on missing transparency/risk persistence, missing owner approval manifest, and mandatory runner-injected strategy.
- Contract GREEN: the planner publishes the pending assets gate and carries `needs_transparency`/`material_risks`; preparation derives key-color settings from the checksum-bound contract/raw validation; `--key-color #ff00ff` accepts only measured-safe evidence and publishes the first immutable contract revision.
- Security-focused regression: `rtk python3 -m unittest tests.test_full_skill_case -v` ran 9 tests in 24.272 seconds, all passing.
- Full regression: `rtk python3 -m unittest discover -s tests` ran 348 tests in 31.270 seconds, all passing.
- Plugin verification: `rtk python3 scripts/verify_plugin.py` reports `Pixsembly plugin verified: 11 skills`.

## Authentic workflow evidence

Run in a nonexistent or empty real directory whose existing ancestors are not symlinks:

`rtk python3 scripts/run_full_skill_case.py --output /private/tmp/pixsembly-aurora-case-authentic`

The owner workflow performs these externally visible operations:

1. Design brief/prompt CLIs persist Aurora-only content.
2. The mockup generation CLI calls a loopback fake provider and publishes its pending design manifest; `pixsembly_state.py approve ... --approved-by user` records real interactive approval.
3. Planning init/propose/review/crop persists the plan, material risk, transparency intent, crop, and pending assets manifest; `pixsembly_state.py automatic` records automation approval.
4. Prompt generation selects measured-safe magenta through its public option and publishes prompt/contract checksums. The provider prompt contains `#ff00ff`.
5. The case makes exactly two loopback provider calls: one mockup call and one asset call. A second public asset-resume command makes zero calls. Preparation consumes raw validation and contract evidence, removes boundary magenta, and retains opaque internal green.
6. The Aurora expected candidate is supplied to the extraction CLI with actual mockup/prepared checksums; validation publishes a strict UI IR manifest.
7. Frontend generation publishes static HTML plus checksum-bound frontend evidence.
8. The public capture helper runs installed local Google Chrome at 800×600 against the generated `file://` page. Baseline comparison scores 1.0.
9. A public frontend regeneration applies a real 24px shift; its captured screenshot scores below 1.0 and produces style corrections. The orchestrator returns that exact correction path, which is consumed by another public frontend generation.
10. The verification-loop CLI reads the shifted and corrected persisted reports and records `max_iterations`; it does not accept invented score history.

Runner-created requirements, candidates, the sentinel, the UI IR candidate, and correction input are checksum-snapshotted in a separate `orchestration-input` ledger entry. Every public command declares its canonical expected owner outputs, and only changed members of that set are attributed to the specialist and snapshotted immediately. The independent test recomputes live and snapshot checksums, validates every stage manifest envelope, verifies manifest outputs, inspects both approval actors, checks explicit provider accounting (`total=2`, `mockup=1`, `asset=1`, `resume=0`), derives pixel results, checks correction semantics/stop provenance, and scans text artifacts for secrets.

Frontend attribution follows the owner's actual paths: live `index.html`, live `src/styles/pixsembly.css`, the generation report and manifest, plus every `.pixsembly/frontend/generated/...` manifest output. Every manifest-declared generated output is snapshotted immediately after each of the initial, shifted, and corrected frontend revisions, including unchanged outputs, so each command's generated snapshot set exactly equals its manifest output set.

Python subprocesses load `tests/fakes/sitecustomize.py`, which denies non-loopback `connect`, `connect_ex`, and `create_connection` calls. Chrome runs behind a loopback deny proxy and under `/usr/bin/sandbox-exec` with outbound networking denied except loopback. Chrome requires general `network-bind` permission for its local Unix process-singleton socket; this does not permit non-loopback outbound connections, and the report deliberately claims only zero successful non-loopback outbound connections—not absence of non-loopback sockets. Its real-schema netlog is audited for IPv4, bracketed IPv6, peer, remote, and address events, including failed events. The report lists every observed external attempt with its negative error and enforcement layer (`os_network_sandbox` or `loopback_deny_proxy`); Chrome's IPv6 reachability probe is therefore preserved as OS-blocked evidence rather than hidden or described as no attempt.

## Output safety

The runner never recursively deletes an output directory. It traverses from the filesystem root with held `O_DIRECTORY|O_NOFOLLOW` descriptors, creates the leaf relative to the held parent, verifies emptiness through the leaf descriptor, and detects ancestor replacement before publication. It accepts the exact macOS root-owned `/tmp -> private/tmp` platform alias after `lstat` validation so the documented `/tmp/pixsembly-aurora-case-*` command works; every other symlink ancestor and every nonempty directory—even one containing `.pixsembly-aurora-case-owned`—is rejected without modifying user data.

## Remaining risks

- Chrome pixel identity assumes the installed local Chrome rasterizer and Arial metrics used to create the checked reference. The case fixes viewport and device scale; a materially different Chrome/font installation may produce a legitimate visual mismatch rather than silently passing.
- The macOS Chrome confinement path intentionally fails closed when `/usr/bin/sandbox-exec` is unavailable; supporting another operating system requires an equivalent enforceable network sandbox.
