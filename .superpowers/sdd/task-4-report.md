# Task 4 Report

## Result

Integrated the Task 1-3 background contract, raw validation, failure, and retry artifacts into the existing eleven-skill orchestrator and public installation surface. No public skill was added, removed, or merged.

## RED evidence

Command:

`rtk python3 -m unittest tests.test_orchestrator tests.test_contracts -v`

Observed six expected failures: missing/stale background contracts incorrectly routed to generation, invalid raw validation incorrectly routed to preparation, automatic retry authority was ignored, arbitrary unbound raw entry was accepted, and contract checksum drift did not stale downstream state.

Documentation RED:

`rtk python3 -m unittest tests.test_contracts tests.test_skill_layout -v`

Observed the expected installation-surface failure because the background-contract path and raw-validation contract were undocumented.

## GREEN evidence

- `rtk python3 scripts/verify_plugin.py` -> `Pixsembly plugin verified: 11 skills`
- `rtk python3 -m unittest tests.test_orchestrator tests.test_contracts tests.test_skill_layout -v` -> 40 tests passed
- `rtk python3 -m unittest discover -s tests -v` -> completed with exit status 0
- `rtk git diff --check` -> no whitespace errors

## Public behavior

- Missing or checksum-stale transparent background contracts route to `writing-asset-prompts`.
- Passed raw validation must bind the current raw, prompt, and contract checksums before preparation.
- Failed raw validation or a completed raw-generation failure never reaches destructive preparation.
- Interactive failure returns `request_background_retry_approval`.
- Automatic retry routes to generation only for an exact, mode/actor-matching, positive unspent authorization record.
- Contract checksum drift stales contract/raw/prepared records and propagates through UI IR, frontend, and verification.
- Arbitrary raw entry without the contract/metadata checksum chain returns a closed invalid state or routes to the missing contract owner.

## Self-review

- Kept runtime isolation: the orchestrator imports no sibling skill script.
- Preserved the exact eleven-skill public layout and added the existing background schema to verifier coverage.
- Used confined `.pixsembly` artifact resolution and checksum verification before reuse.
- Retry authorization rejects additional/missing fields, unsafe relative paths, malformed checksums, wrong actor/mode, non-integer counters, and exhausted budgets.
- Corrected an integration mismatch found during review: Task 2 failure state contains a failure artifact but no raw record, so failure-only resume now enters the approval policy instead of looking like an initial generation.

## Risks

- Multiple transparent assets are evaluated in sorted `(screen_id, asset_id)` order and one next action is returned; remaining assets are reevaluated on the next invocation.

## Review remediation

The first review failed because the implementation treated background contracts and raw outputs as global singletons and performed only routing-level validation. The corrected implementation now:

- accepts exactly one current completed contract per `(screen_id, asset_id)` while rejecting duplicate current records and allowing unrelated/stale revisions;
- validates the complete closed background-contract and candidate schemas locally, including finite numeric bounds and canonical paths;
- validates the complete raw metadata/validation envelope and checksum bindings per asset;
- hashes the actual prompt and reference-crop bytes and propagates their drift through raw, prepared, UI IR, frontend, and verification state;
- validates exact retry authorization, failure evidence, next contract, next prompt/reference, actor/mode, revisions, candidates, attempts, consumed count, and budget equations;
- reads every security-sensitive asset artifact using descriptor-relative `O_NOFOLLOW` traversal without sibling skill imports;
- covers two simultaneous transparent assets plus extra-field, nonfinite, traversal, checksum, and symlink adversarial cases.

Fresh evidence after remediation:

- focused orchestrator/contracts/layout suite: 46 tests passed;
- plugin verifier: `Pixsembly plugin verified: 11 skills`;
- full discovered suite: 328 tests passed;
- `git diff --check`: clean.

## Final validator parity follow-up

Raw validation evidence is now status-specific instead of accepting arbitrary measurement subsets. Passed records require the producer's complete seven-field measurement set. `key_color_absent` and `background_not_uniform` require exactly the three border measurements; `subject_color_conflict` requires the complete set; `ambiguous_boundary` accepts only the producer's two reachable shapes (empty for undersized images or complete after foreground analysis). Ratios are finite `0..1`, raw border CIE76 values are finite `0..300.0`, and pixel/component counts are non-boolean nonnegative integers. The `300.0` ceiling is a conservative domain for sRGB CIE76 and is deliberately separate from candidate evidence bounds.

All five bounded candidate distance metrics now enforce the producer/generator/preparer `0..200` range locally. A shared mutation corpus proves orchestrator, prompt producer, generator consumer, and preparation consumer all reject negative and out-of-range values.

Final fresh evidence: 29 orchestrator tests passed, 22 contract/layout tests passed, plugin verifier still reports exactly 11 skills, and the complete 333-test suite passed.

A final real-producer regression uses a green image against a magenta key contract (CIE76 about `235.61`) and proves the resulting `key_color_absent` evidence is accepted and routed to retry approval. Values above `300.0` and nonfinite values remain rejected; candidate metrics remain `0..200`.
