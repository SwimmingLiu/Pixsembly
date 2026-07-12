# UI IR Authoring Contract

The candidate is a JSON object with exactly these fields. The writer adds `schema_version: "1.0"`.

| Field | Authoring requirement |
|---|---|
| `project` | Stable project identity and display name |
| `screen` | Stable screen `id` matching the requested output |
| `viewport` | Confirmed reference width, height, and unit |
| `breakpoints` | Stable breakpoint IDs and min/max constraints |
| `design_tokens` | Named colors, spacing, typography, radii, shadows, and other repeated values |
| `component_tree` | Semantic tree with globally unique stable component IDs |
| `asset_bindings` | One-to-one component/asset bindings to prepared manifest paths |
| `interactions` | Framework-neutral triggers, targets, and state changes |
| `confidence` | Number from 0 through 1 |
| `source_references` | Confirmed mockup and bound prepared-asset paths plus checksums |

## Component tree

Every node requires `id` and `type` and may contain only `layer`, `layout`, `responsive`, `children`, `text`, and `asset_id`. All identities and token names are stable lowercase slugs. Layout and responsive-change objects are closed: mode, direction, columns, anchor, gap, and padding only.

Use `layout.mode: "flow"`, `"grid"`, or `"flex"` for ordinary page structure. `layout.mode: "absolute"` is reserved for nodes whose `type` is `asset`, `decorative`, `layer`, or `overlay`, or a node explicitly marked with boolean `layer: true` and backed by a prepared asset binding/source reference. Responsive changes obey the same rule. Absolute coordinates must express genuine stacking, never compensate for an unclear normal layout.

Breakpoints are ordered, non-overlapping pixel ranges within the confirmed viewport. Interactions contain exactly `id`, `event`, `action`, and an existing component `target_id`. Token groups are exactly colors, spacing, typography, and radii; values use normalized hex colors, nonnegative numbers, or exact family/size/weight typography records.

## Asset evidence

An asset node carries its stable `asset_id`. Its binding repeats that ID, names the component ID, and uses the project-relative `assets/prepared/<screen-id>/<asset-id>.png` path recorded by the prepared-assets manifest. Add a matching `prepared_asset` source reference with the manifest checksum. Also add exactly one `confirmed_mockup` reference matching the approved design manifest.

## Stage separation

Describe what the confirmed mockup means. Do not add fields such as `framework_code`, `validation_corrections`, implementation notes, visual diff fixes, or speculative responsive repairs. Those belong to later validation and frontend stages.
Ordinary visible prose may use words such as “fix”; the writer rejects only reserved stage fields and unmistakable embedded validation-correction, visual-diff instruction, React/JSX, or CSS source payloads.
Code payload detection includes React element construction, JS/TS arrow declarations, and CSS rule/declaration blocks; these are implementation artifacts, not semantic UI IR content.
