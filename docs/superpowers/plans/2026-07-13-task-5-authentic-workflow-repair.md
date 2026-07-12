# Task 5 Authentic Workflow Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the self-reported Aurora case with an independently audited workflow composed only of public owner commands and their real artifacts.

**Architecture:** Add missing owner-side lifecycle publication at the command boundaries, preserve immutable plan/background evidence across stages, and make the case runner a confined command orchestrator plus provenance recorder. The test derives success from manifests, files, provider traffic, browser screenshots, and verification history rather than trusting report booleans.

**Tech Stack:** Python unittest, Pillow, JSON manifests/schemas, loopback fake OpenAI-compatible HTTP, local Chrome/Playwright, static HTML.

## Global Constraints

- No paid provider or non-loopback socket.
- No runner-written owner artifact or completed stage manifest.
- Runner inputs have a separate orchestration ledger; every specialist ledger claim includes command, exit code, an explicit canonical expected-output set, and an immediate checksum-valid snapshot of changed owner outputs only.
- Output setup uses held no-follow directory descriptors, accepts only a nonexistent or empty real directory, permits only the verified root-owned macOS `/tmp -> private/tmp` alias, rejects other symlink ancestors and all nonempty directories, and never recursively deletes output.
- Chrome runs behind a loopback deny proxy under an OS network sandbox. The report claims zero successful external connections and explicitly records all OS-blocked attempts and negative errors from the real netlog.
- Chrome's sandbox permits general `network-bind` for its local Unix process-singleton socket, while non-loopback outbound connections remain denied. Therefore the invariant is precisely zero successful non-loopback outbound connections, not zero non-loopback socket operations.
- Derive `skills_verified` from the exact canonical non-orchestration ledger set and publish `status: passed` only after manifest/checksum, provider, network, pixel, UI, frontend, visual, stop, and provenance validators all succeed.
- Provider accounting is derived from traffic: exactly two calls total (one mockup and one asset), with zero calls on asset resume.

---

### Task 1: Owner contract continuity

**Files:** Modify planner, prompt, preparation, UI IR, frontend, and verification public scripts; test their existing unit suites.

- [ ] Add failing tests proving planner persists transparency intent/material risks and preparation derives the strategy from the approved contract without a plan mutation.
- [ ] Run focused tests and confirm contract-shape failures.
- [ ] Implement the minimal owner-side fields/public approval mechanism and manifest publication.
- [ ] Re-run focused tests and commit.

### Task 2: Authentic Aurora fixtures and browser path

**Files:** Replace `examples/aurora-weather/*`; modify capture helper only if local browser discovery needs it.

- [ ] Add failing fixture/capture assertions for Aurora-only text, source evidence, fixed viewport, and generated HTML screenshot comparison.
- [ ] Confirm local Chrome/Chromium/Playwright availability and record exact executable evidence.
- [ ] Build consistent deterministic mockup, candidate, expected UI IR, and shifted correction input.
- [ ] Re-run visual/UI tests and commit.

### Task 3: Safe provenance runner

**Files:** Rewrite `scripts/run_full_skill_case.py` and `tests/test_full_skill_case.py`.

- [ ] Add failing independent audit tests for owner commands, strict manifests, approvals, socket confinement, output ownership, provider prompt, resume, correction routing, and secret scan.
- [ ] Confirm failures expose each old self-reported shortcut.
- [ ] Implement confined workspace creation, public command execution, provenance ledger, and derived summary.
- [ ] Run runner, focused tests, full suite, plugin verifier, diff check, and update `task-5-report.md` with exact evidence.
- [ ] Commit the repair.
