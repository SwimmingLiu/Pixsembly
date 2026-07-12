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

Every node requires `id` and `type`. Add `children` for hierarchy, `text` or semantic content fields where visible content is known, `layout` for structural intent, and `responsive` for breakpoint-specific constraint changes.

Use `layout.mode: "flow"`, `"grid"`, or `"flex"` for ordinary page structure. `layout.mode: "absolute"` is reserved for nodes whose `type` is `asset`, `decorative`, `layer`, or `overlay`, or a node explicitly marked `layer: true`. Absolute coordinates must express genuine stacking, never compensate for an unclear normal layout.

## Asset evidence

An asset node carries its stable `asset_id`. Its binding repeats that ID, names the component ID, and uses the project-relative `assets/prepared/<screen-id>/<asset-id>.png` path recorded by the prepared-assets manifest. Add a matching `prepared_asset` source reference with the manifest checksum. Also add exactly one `confirmed_mockup` reference matching the approved design manifest.

## Stage separation

Describe what the confirmed mockup means. Do not add fields such as `framework_code`, `validation_corrections`, implementation notes, visual diff fixes, or speculative responsive repairs. Those belong to later validation and frontend stages.
