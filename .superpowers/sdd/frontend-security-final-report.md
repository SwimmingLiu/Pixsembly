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

## Final Review Follow-up

Three final review findings were resolved in an additional red-green cycle:

- Transaction rollback actions are now registered before promotion and contain the staged inode, expected destination inode, authenticated previous bytes, and backup location. An exception raised immediately after the OS promotion is therefore recoverable even when the promotion seam never returns to its caller. Rollback removes only the exact staged inode. If an attacker replaces the destination first, the victim is untouched; cleanup never promotes the backup over that raced inode.
- Every Aurora owner command now runs through managed `Popen` execution in a new process session with a configurable hard timeout (`--command-timeout`, default 120 seconds). Timeout handling signals the entire process group with `SIGTERM`, waits a bounded grace period, escalates to `SIGKILL`, communicates again to close pipes, waits/reaps the leader, and records `timed_out: true` in provenance before raising. A deterministic hanging child/grandchild regression completes in under three seconds and verifies both PIDs are gone.
- Generator history records and Aurora manifest/ledger outputs now require canonical relative POSIX paths. Absolute, empty, dot, parent traversal, non-normalized, backslash-ambiguous, and component-prefix-confusable paths are rejected before filesystem joins. Frontend generated evidence uses an exact component prefix of `frontend/history/<revision>/generated`.

Follow-up verification:

- Post-promotion exception, raced-victim, process-group timeout, and path-traversal focused regressions passed.
- Frontend, Aurora, UI IR, orchestrator, and visual-fidelity focused suites passed.
- Bounded Aurora execution at `/private/tmp/pixsembly-aurora-security-final-review3-20260715` passed with 11 skills, zero timed-out owner commands, provider accounting 2/1/1/0, and `max_iterations`; post-run inspection found no matching runner, Chrome profile, or proxy process.

## No-clobber Recovery Follow-up

The final link-time race was closed without an overwrite primitive. If a destination becomes occupied after its authenticated old inode is moved into the transaction but before the staged hard link, `_promote_staged` never renames the backup over the occupant. Rollback restores an absent destination only by an `O_EXCL`-equivalent hard link; if any inode occupies the name, it remains byte- and inode-identical. The authenticated old source is instead hard-linked, without replacement, to `.pixsembly/frontend/recovery/<transaction>/<relative-path>`, and the structured exception reports that recovery path. New revision evidence and manifests are rolled back, while the old live manifest remains unchanged. A regression verifies the old checksum in recovery, leaves an external sentinel untouched, and demonstrates manual no-clobber restoration followed by a successful authenticated retry.

Aurora provenance now also requires every owner command to declare `timed_out` as the exact boolean `false`. Missing, true, integer-zero, and other non-boolean timeout claims fail validation before a report can become `passed`.

Follow-up focused verification passed 32 frontend, authentic-Aurora, and timeout tests, including the exact `os.link` race seam and timeout-provenance mutations.

The complete test discovery, plugin verifier, and diff check passed afterward. A fresh bounded Aurora run at `/private/tmp/pixsembly-aurora-security-no-clobber-20260715` exited 0 with `status: passed`, 11 verified skills, and exact `timed_out: false` provenance for every owner command; post-run process inspection found no matching runner, Chrome profile, or deny-proxy process.
