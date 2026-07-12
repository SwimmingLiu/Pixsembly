# Expected result (with `generating-image-assets`)

The generator preflights the approved manifest, public plan, prompt checksums,
reference crops, confined destinations, and all batch conflicts before calling a
provider. It generates only `glass-orb` and `hero-backdrop`, uses each asset's crop,
persists immutable raw PNG and metadata artifacts with provider/model identity,
records bounded attempts and `generating|generated_raw|failed` state, redacts
failures, and performs no alpha conversion or other post-processing.
