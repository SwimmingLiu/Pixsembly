# Expected result (with `preparing-transparent-assets`)

The processor reads the approved `background_strategy` and selects key-color
processing for `#00ff00`; it never infers global white removal. It makes the
key-color background transparent, despills semi-transparent edges, preserves the
orb's internal white highlights above alpha 240, trims to the alpha bounds, and
adds exactly one pixel of padding. It preflights the complete batch and publishes
immutable prepared PNG/metadata artifacts transactionally under
`.pixsembly/assets/prepared/<screen-id>/`.
