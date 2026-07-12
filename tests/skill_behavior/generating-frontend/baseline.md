# Baseline (without `generating-frontend`)

## Verbatim response

> Which frontend stack should I use—React, Vue, or plain HTML? If you prefer, I can scaffold a React page from the design data.

## Failure analysis

The response exposed internal adapter choices and asked for technical details already established by the Vue dependency. Its React suggestion risks introducing a second framework. It also gave no commitment to preserve the validated IR or refuse overwriting user-owned source files.
