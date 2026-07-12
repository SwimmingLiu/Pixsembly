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
  if [[ -n ${PIXSEMBLY_CHROME_PROFILE:-} ]]; then
    profile=$PIXSEMBLY_CHROME_PROFILE
    mkdir -p "$profile"
  else
    profile=$(mktemp -d)
    trap 'rm -rf "$profile"' EXIT
  fi
  netlog=()
  [[ -n ${PIXSEMBLY_NETLOG:-} ]] && netlog=("--log-net-log=$PIXSEMBLY_NETLOG" "--net-log-capture-mode=Everything")
  proxy=()
  [[ -n ${PIXSEMBLY_PROXY_SERVER:-} ]] && proxy=("--proxy-server=$PIXSEMBLY_PROXY_SERVER" '--proxy-bypass-list=localhost;127.0.0.1;[::1]')
  sandbox=()
  [[ -n ${PIXSEMBLY_SANDBOX_PROFILE:-} ]] && sandbox=(/usr/bin/sandbox-exec -p "$PIXSEMBLY_SANDBOX_PROFILE")
  "${sandbox[@]}" "$PIXSEMBLY_CHROME" --headless --no-sandbox --user-data-dir="$profile" --disable-gpu --disable-background-networking \
    --disable-component-update --disable-sync --disable-default-apps --disable-extensions \
    --disable-client-side-phishing-detection --disable-domain-reliability \
    --disable-features=AsyncDns,DnsOverHttps,OptimizationHints,MediaRouter --dns-prefetch-disable \
    --no-first-run --no-default-browser-check --safebrowsing-disable-auto-update \
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost' \
    "${proxy[@]}" "${netlog[@]}" --virtual-time-budget=1000 --hide-scrollbars --force-device-scale-factor=1 \
    --window-size="$width,$height" --screenshot="$output" "$url" >/dev/null 2>&1 &
  chrome_pid=$!
  for _ in {1..200}; do
    [[ -s $output ]] && break
    kill -0 "$chrome_pid" 2>/dev/null || break
    sleep 0.05
  done
  kill -TERM "$chrome_pid" 2>/dev/null || true
  wait "$chrome_pid" 2>/dev/null || true
  [[ -s $output ]] || { echo "Chrome did not produce a screenshot." >&2; exit 1; }
  [[ -z ${PIXSEMBLY_NETLOG:-} || -s $PIXSEMBLY_NETLOG ]] || { echo "Chrome did not produce a netlog." >&2; exit 1; }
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
