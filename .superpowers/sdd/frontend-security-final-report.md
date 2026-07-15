# Frontend Security Final Report

## Outcome

The frontend generator now anchors every project, UI IR, history, source, evidence, and manifest operation to a target directory descriptor opened from `/` one lexical component at a time with `O_DIRECTORY|O_NOFOLLOW`. It never resolves an untrusted target through symlinks. The fixed root-owned macOS `/var -> private/var` platform alias is validated explicitly so Python temporary directories remain usable; arbitrary symlink ancestors are rejected. All subsequent reads and writes traverse descriptor-relative paths while holding the trusted root and destination directory descriptors.

Before source planning or mutation, regeneration strictly authenticates the current frontend lifecycle manifest, its exact input and output records, live input checksums, immutable generated evidence, corresponding live source bytes, and the complete contiguous history from revision 1 through `revision - 1`. History manifests must have exact revision identities, closed record shapes, unique revision-scoped output paths, valid lifecycle envelopes, and checksum-valid generated evidence. A missing, deleted, forged, conflicting, or malformed older revision aborts without changing source. A missing archive for the authenticated current revision may be created only from those authenticated current bytes; an existing conflicting archive is never replaced.

Every new source file, generation report, immutable generated snapshot, current-revision archive, revision manifest, and live manifest is written into an isolated transaction directory before publication begins. Destination ownership and inode identities are preflighted through held descriptors. Immutable artifacts use no-clobber hard-link publication. Replaceable files are moved to transaction-local backups, and any archive, evidence, revision-manifest, or current-manifest failure rolls published files back in reverse order without following attacker-controlled replacements.

The Aurora `validate_case_report` boundary now validates every snapshotted frontend history manifest, requires exact contiguous revision identity and completed status, rejects extra or malformed fields and duplicate paths, and binds every declared output path and checksum to the immutable generated snapshot produced by that same frontend command. Malformed-manifest and forged-checksum mutations leave the report in `failed` state.

## TDD Evidence

The red tests first demonstrated that the previous implementation followed a target ancestor before its leaf no-follow check, accepted missing and forged history, reached immutable publication before authenticating a forged current checksum, and had no transactional promotion seam. The green tests cover:

- lexical target ancestor symlinks and deterministic ancestor replacement with an untouched victim;
- missing earlier history, forged revision identity, forged generated evidence, forged current checksums, and forged stale revisions before source writes;
- injected evidence, current-revision archive, revision-manifest, and live-manifest failures with byte-identical live source and manifest rollback;
- Aurora history-manifest shape and output-checksum mutations.

## Verification

- `rtk python3 -m unittest tests.test_frontend_generation` — passed, 26 tests.
- `rtk python3 -m unittest tests.test_frontend_generation tests.test_full_skill_case tests.test_ui_ir tests.test_orchestrator tests.test_visual_fidelity` — passed after the Aurora mutation expectation was normalized to `RuntimeError`.
- `rtk proxy python3 -m unittest discover -s tests -q` — passed; negative-path fixtures emitted their expected diagnostics.
- `rtk python3 scripts/verify_plugin.py` — passed: `Pixsembly plugin verified: 11 skills`.
- `rtk git diff --check` — passed.
- Bounded 120-second child execution of `python3 scripts/run_full_skill_case.py --output /private/tmp/pixsembly-aurora-security-final-20260715` — exit 0; `status: passed`; 11 skills; provider calls total 2, asset 1, mockup 1, resume 0; stop reason `max_iterations`.
- Post-run process inspection found no matching Aurora runner, Chrome profile, or deny-proxy process.

The browser run completed normally after the deterministic security work. No browser/proxy hang or orphan process reproduced.
