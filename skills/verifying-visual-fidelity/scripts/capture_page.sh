#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
  echo "Usage: capture_page.sh URL WIDTHxHEIGHT OUTPUT.png" >&2
  exit 2
fi

url=$1
viewport=$2
output=$3
if [[ ! $viewport =~ ^([0-9]+)x([0-9]+)$ ]]; then
  echo "Invalid viewport '$viewport'; expected WIDTHxHEIGHT (for example 1440x900)." >&2
  exit 2
fi
width=${BASH_REMATCH[1]}
height=${BASH_REMATCH[2]}

if [[ -n ${PIXSEMBLY_CHROME:-} ]]; then
  if [[ ! -x $PIXSEMBLY_CHROME ]]; then
    echo "Configured Chrome executable is unavailable." >&2
    exit 3
  fi
  mkdir -p "$(dirname "$output")"
  netlog=()
  [[ -n ${PIXSEMBLY_NETLOG:-} ]] && netlog=("--log-net-log=$PIXSEMBLY_NETLOG" "--net-log-capture-mode=Everything")
  "$PIXSEMBLY_CHROME" --headless --disable-gpu --disable-background-networking --disable-component-update \
    --disable-sync --no-first-run --no-proxy-server '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost' \
    "${netlog[@]}" --hide-scrollbars --force-device-scale-factor=1 \
    --window-size="$width,$height" --screenshot="$output" "$url" >/dev/null 2>&1
  exit 0
fi
if ! command -v npx >/dev/null 2>&1 || ! npx --no-install playwright --version >/dev/null 2>&1; then
  echo "Missing browser dependency: install Playwright and Chromium (npm install -D playwright && npx playwright install chromium), or set PIXSEMBLY_CHROME." >&2
  exit 3
fi

mkdir -p "$(dirname "$output")"
error_file=$(mktemp)
if ! npx --no-install playwright screenshot --browser chromium --viewport-size "$width,$height" "$url" "$output" 2>"$error_file"; then
  if grep -Eqi 'executable does not exist|browser.*not (found|installed)|chromium.*missing' "$error_file"; then
    echo "Missing Chromium browser: run npx playwright install chromium." >&2
    rm -f "$error_file"
    exit 3
  fi
  cat "$error_file" >&2
  rm -f "$error_file"
  exit 1
fi
rm -f "$error_file"
