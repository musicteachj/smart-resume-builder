#!/usr/bin/env bash
# Resume IQ's smoke checks, run by deploy.sh once the service has settled, and by hand at go-live.
#
# Every request goes to the load balancer at ALB_DNS_NAME while naming the real host, through
# `curl --connect-to`, so the checks work before the DNS record exists and after. Each check retries
# until it passes or its own deadline passes (measured with bash's SECONDS), SMOKE_DELAY_SECONDS apart
# (5, and never less than 1), and always makes at least one request. The first check (`/`) has SMOKE_FIRST_SECONDS (180),
# because services-stable can answer as soon as the task is running, before the load balancer counts
# the new target healthy (its checks run every 15 seconds and need 2 passes, after the target
# registers), and the load balancer answers 503 at once until then, so a count of tries would run out
# in under a minute. Each later check has SMOKE_SECONDS (30) of its own, so one transient error after
# the target is healthy does not fail a healthy deploy. Each request gives up after 10 seconds, so the
# worst case, with the first check and four later ones, is about 181 + 10 + 4 x (31 + 10) = 355 seconds, about
# 6 minutes (a window, the extra second SECONDS needs, and a last request). A check that runs out of time exits 1 at once, naming it, without
# running the checks after it.
#
# Each app repository supplies its own smoke.sh, with its own host and checks: deploy.sh only calls
# $script_dir/smoke.sh, and knows nothing of this file's host.
set -euo pipefail

: "${ALB_DNS_NAME:?ALB_DNS_NAME is required}"
host=resumeiq.jameslittlefield.net
first_seconds="${SMOKE_FIRST_SECONDS:-180}"
later_seconds="${SMOKE_SECONDS:-30}"
delay="${SMOKE_DELAY_SECONDS:-5}"

# Each setting must be a whole number of seconds (the two windows 0 or more, the delay 1 or more, so the
# loop can never hit the shared load balancer with no pause); anything else is a mistake to name, not to
# guess at.
for setting in SMOKE_FIRST_SECONDS:"$first_seconds" SMOKE_SECONDS:"$later_seconds" SMOKE_DELAY_SECONDS:"$delay"; do
  if [[ ! "${setting#*:}" =~ ^[0-9]+$ ]]; then
    echo "smoke.sh: ${setting%%:*} must be a non-negative whole number, got '${setting#*:}'" >&2
    exit 2
  fi
done
if ((10#$delay < 1)); then
  echo "smoke.sh: SMOKE_DELAY_SECONDS must be at least 1, got '$delay'" >&2
  exit 2
fi
first_seconds=$((10#$first_seconds))
later_seconds=$((10#$later_seconds))
delay=$((10#$delay))

# fetch <method> <path>: the body, then the status code on a line of its own. The address goes last.
# A POST sends an empty JSON object, so the request is a well-formed one the app can refuse on its own terms.
fetch() {
  local extra=()
  if [[ "$1" == POST ]]; then extra=(-X POST -H 'Content-Type: application/json' --data '{}'); fi
  curl -sS --max-time 10 --connect-to "$host:443:$ALB_DNS_NAME:443" \
    -w '\n%{http_code}' ${extra[@]+"${extra[@]}"} "https://$host$2"
}

# The things a body is checked for, read from stdin. Some checks need only the status.
anything() { cat >/dev/null; }
the_web_app() { grep -qF 'id="root"'; }
the_demo_status() { jq -e 'type == "object" and .demo_mode == true' >/dev/null; }

# check <seconds> <method> <path> <status> <body check>: the expected status, and a body that passes,
# retried until it does or <seconds> have gone by since this check began. The first request is always
# made. SECONDS counts whole seconds, so the extra second keeps a check from stopping up to a second
# before its stated time.
check() {
  local seconds="$1" method="$2" path="$3" status="$4" body_check="$5" response remaining deadline=$((SECONDS + $1 + 1))
  while true; do
    if response="$(fetch "$method" "$path")" &&
      [[ "${response##*$'\n'}" == "$status" ]] &&
      "$body_check" <<<"${response%$'\n'*}" 2>/dev/null; then
      echo "PASS: $method $path"
      return 0
    fi
    # Sleep the delay, or only what is left of the window if that is less, so a check retries for all
    # of its stated time and no longer.
    remaining=$((deadline - SECONDS))
    if ((remaining <= 0)); then break; fi
    sleep "$((delay < remaining ? delay : remaining))"
  done
  echo "FAIL: $method $path did not answer $status with the expected body within $seconds seconds" >&2
  return 1
}

# `set -e` ends the script at the first check that fails (existing behavior, guarded by a test).
# Password sign-in is closed in demo mode (404): visitors start as demo guests, never by password.
check "$first_seconds" GET / 200 the_web_app
check "$later_seconds" GET /health/ready 200 anything
check "$later_seconds" POST /api/auth/login 404 anything
check "$later_seconds" GET /api/demo/status 200 the_demo_status
# The tailoring routes are mounted: a signed-out GET of one run answers 401 (the route exists and asks for a login;
# the web app's catch-all page or a missing route would not). A GET, never a POST: it costs nothing and the WAF
# counts only POSTs to /api/ai/.
check "$later_seconds" GET /api/ai/tailor-runs/00000000-0000-0000-0000-000000000000 401 anything
