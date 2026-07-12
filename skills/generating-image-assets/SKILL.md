---
name: generating-image-assets
description: Use when confirmed Pixsembly asset prompts and approved reference crops need immutable raw provider outputs before asset post-processing.
---

# Generating Image Assets

## Overview

Generate only confirmed plan assets. This skill binds every raw result to its
prompt, reference crop, provider, model, and checksums; raw generation never
performs transparency conversion or other image cleanup.

## Required workflow

1. Require an approved `.pixsembly/assets/manifest.json` and confirmed entries in
   `.pixsembly/assets/assets-plan.json`.
2. Preview the complete batch with `--dry-run`. Verify that each request uses its
   asset-specific crop, never the full mockup.
3. Run `generate-assets`. The successful path makes exactly one provider call per
   asset, validates the immutable background contract locally, and stages the
   whole batch before promotion.
4. Inspect `.pixsembly/assets/raw/<screen-id>/<asset-id>.png` and adjacent
   `.png.json`. A raw path is immutable; change the plan/revision contract rather
   than overwriting it.
5. Hand only raw artifacts whose adjacent metadata contains a checksum-bound,
   passed `background_validation` record to a separate post-processing skill.

```bash
python3 skills/generating-image-assets/scripts/generate_assets.py generate-assets \
  --project-root "$PWD" --model gpt-image-2 --dry-run
python3 skills/generating-image-assets/scripts/generate_assets.py generate-assets \
  --project-root "$PWD" --model gpt-image-2
```

A provider-exhaustion or background-validation failure stops without publishing a
completed raw asset. It writes a cryptographically unique immutable failure artifact;
that file becomes logically authoritative only when a checksum-bound
`raw_generation_failure` manifest record commits successfully. An unreferenced orphan
is untrusted and cannot block a later unique publication. The artifact contains only the failed screen/asset contract,
revision, candidate, cumulative attempt count, failure code, optional raw checksum,
and redacted details.
Before each provider call, the pending `asset_raw` record commits a 128-bit
`attempt_id` and its exact `failure_candidate_path`. If failure authority could not
commit, the next invocation validates and reconciles only that named candidate under
the generation lock, without another provider call. Missing, malformed, mismatched,
or duplicate pending state fails closed; unrelated orphans never gain authority.
It is never implicit retry authority. Interactive retry requires recorded user approval
for a new immutable prompt/background-contract revision; automatic retry
requires an explicit configured budget and next approved candidate. Start a new
invocation only after that record exists. `--max-attempts` grants a bounded retry
budget for provider transport errors, not contract-validation failures. Every
failure is redacted; never paste credentials into arguments or logs.

Retry authority is a completed manifest output with the exact fields `kind`
(`background_retry_authorization`), `status` (`approved`), `schema_version`
(`1.0`), `screen_id`, `asset_id`, `mode`, `actor`, `prior_attempt_count`,
`prior_contract_checksum`, `prior_contract_revision`, `failure_path`,
`failure_checksum`, `next_candidate`,
`next_contract_path`, `next_contract_checksum`, `next_contract_revision`,
`additional_attempt_budget`, and `consumed_count`. The next revision and candidate
must differ from the failed contract. The actor is `user` in
interactive mode and `automation` in automatic mode. Consumption is persisted
before every call; stale, exhausted, duplicated, or replayed authority stops.
An exhausted authorization may validate only as historical evidence for reconciling
the attempt it already consumed; it never grants another provider call.
