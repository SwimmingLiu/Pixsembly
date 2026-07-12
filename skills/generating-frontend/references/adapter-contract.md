# Internal adapter contract

All adapters consume the same validated UI IR and optional correction object. Corrections may contain `text` (component ID to replacement text) and `styles` (component ID to CSS declarations); the input IR remains immutable.

| Adapter | Detection evidence | Page output |
|---|---|---|
| React | `react` package dependency | `src/components/<Screen>.tsx` |
| Vue | `vue` package dependency | `src/components/<Screen>.vue` |
| HTML | Empty authorized target only | `index.html` |

Every adapter also writes `src/styles/pixsembly.css`. Asset bindings use their IR `prepared_path`. A generated file is owned only when its first bytes are the exact comment header for its file type; marker text elsewhere never establishes ownership. Existing differing files without that leading header are conflicts unless the caller explicitly supplies `--overwrite`. Every run records created, updated, skipped, and conflicted relative paths in `.pixsembly/frontend/generation-report.json`.
