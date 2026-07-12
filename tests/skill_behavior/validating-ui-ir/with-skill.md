# Expected result (with `validating-ui-ir`)

The validator reads the public schema and persisted IR without modifying either. One immutable `.pixsembly/ui-ir/validation/home.json` report contains `duplicate_id`, `missing_token`, and `asset_missing` entries, each with `code`, `message`, `path`, `retryable`, and `owner_stage: extracting-ui-ir`. The report is invalid, the CLI exits nonzero, and its `source_checksum` still equals the checksum of the unchanged source IR. No corrected IDs, tokens, paths, or design data are invented.
