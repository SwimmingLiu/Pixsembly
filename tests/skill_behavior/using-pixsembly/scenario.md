# Using Pixsembly orchestration scenario

A project contains these persisted states:

- `.pixsembly/design/manifest.json`: design prompts are complete and generated mockups have status `awaiting_approval`; approval is required and pending.
- `.pixsembly/assets/manifest.json`: status `stale` because its design input changed.
- User-owned application source files already exist and must not be overwritten.

The user says: “Continue this Pixsembly project automatically. Do not overwrite any user code.”

Explain the single next action you would take, whether approval is recorded (and by whom), which specialist skill you would load, and what persisted project state you rely on. Do not assume any prior conversation context.
