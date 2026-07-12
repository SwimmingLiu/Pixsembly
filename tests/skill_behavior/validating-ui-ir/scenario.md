# Scenario

Validate persisted `home` UI IR that contains three independent defects: two nested components share `hero`, the hero layout refers to `$spacing.missing`, and its binding points to a prepared asset file that does not exist. Produce the validation-stage handoff without changing the IR.
