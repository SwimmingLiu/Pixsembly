# Baseline result (without `extracting-ui-ir`)

The baseline response emitted React JSX and CSS for the marketing page. It correctly kept the feature cards in normal grid flow and limited absolute positioning to the genuinely layered hero art, but it produced implementation code instead of UI IR. It referenced prepared paths directly without stable asset binding records or prepared asset IDs. It did not mix validation corrections into extraction, but it also supplied no versioned semantic component tree, token map, viewport constraints, source checksums, or atomic stage artifact.
