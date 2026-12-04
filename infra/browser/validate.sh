#!/usr/bin/env bash
set +x
set -euo pipefail

fail() { echo "Browser validation: $*" >&2; exit 1; }

[[ $# -le 1 ]] || fail "Usage: $0 [EXECUTOR_WORKER_CONTAINER]"
for command in curl docker grep ss systemctl timeout xdpyinfo; do
  command -v "${command}" >/dev/null || fail "Missing command: ${command}"
done

for unit in savis-xvfb.service savis-chrome.service savis-cdp-proxy.service savis-vnc.service; do
  [[ "$(timeout 5s systemctl show --property=LoadState --value "${unit}")" == loaded ]] ||
    fail "${unit} is missing or unavailable."
  [[ "$(timeout 5s systemctl is-enabled "${unit}" 2>/dev/null)" == enabled ]] ||
    fail "${unit} is not enabled at boot."
  timeout 5s systemctl is-active --quiet "${unit}" || fail "${unit} is not active."
done
timeout 5s xdpyinfo -display :99 >/dev/null 2>&1 || fail "X11 display :99 is unavailable."
[[ -d /home/savis/.local/share/savis/maxi-cdp-profile ]] || fail "Chrome profile directory is missing."

bridge_gateways="$(timeout 5s docker network inspect bridge \
  --format '{{range .IPAM.Config}}{{println .Gateway}}{{end}}' 2>/dev/null)" ||
  fail "Cannot inspect Docker's default bridge."
grep -Fxq '172.17.0.1' <<<"${bridge_gateways}" || fail "Docker bridge lacks gateway 172.17.0.1."

check_listeners() {
  local port="$1" allowed="$2" listeners state recv send address peer
  listeners="$(ss -H -ltn "sport = :${port}")" || fail "Cannot inspect TCP port ${port}."
  [[ -n "${listeners}" ]] || fail "No TCP listener on port ${port}."
  while read -r state recv send address peer; do
    [[ "${address}" =~ ${allowed} ]] || fail "Unexpected TCP listener at ${address}."
  done <<<"${listeners}"
}
check_listeners 9222 '^(127\.0\.0\.1|\[::1\]):9222$'
check_listeners 9223 '^172\.17\.0\.1:9223$'
check_listeners 5901 '^(127\.0\.0\.1|\[::1\]):5901$'

for endpoint in 127.0.0.1:9222 172.17.0.1:9223; do
  port="${endpoint##*:}"
  version="$(curl --noproxy '*' --fail --silent --connect-timeout 3 --max-time 5 \
    --header "Host: localhost:${port}" "http://${endpoint}/json/version")" ||
    fail "CDP endpoint ${endpoint} did not respond."
  grep -q '"webSocketDebuggerUrl"[[:space:]]*:' <<<"${version}" ||
    fail "CDP endpoint ${endpoint} did not return debugger metadata."
done
echo "Host checks passed for systemd, X11, CDP, VNC, profile and Docker bridge."

worker="${1:-}"
if [[ -z "${worker}" ]]; then
  worker="$(timeout 5s docker ps --filter label=com.docker.compose.project=savis \
    --filter label=com.docker.compose.service=executor_worker --format '{{.ID}}' 2>/dev/null)" ||
    fail "Cannot list running Executor workers."
  if [[ -z "${worker}" ]]; then
    echo "WARNING: no running SAVIS Executor worker found. Rerun after deployment to check container connectivity." >&2
    exit 0
  fi
  [[ "${worker}" != *$'\n'* ]] || fail "Multiple Executor workers found. Supply the container ID explicitly."
fi

timeout 10s docker exec -i -- "${worker}" python - >/dev/null 2>&1 <<'PY' ||
import os
import socket

import httpx

url = "http://host.docker.internal:9223"
if os.environ.get("BROWSER_CDP_URL") != url:
    raise SystemExit(1)
if socket.gethostbyname("host.docker.internal") != "172.17.0.1":
    raise SystemExit(1)
response = httpx.get(
    f"{url}/json/version",
    headers={"Host": "localhost:9223"},
    timeout=5,
    trust_env=False,
)
response.raise_for_status()
if not response.json().get("webSocketDebuggerUrl"):
    raise SystemExit(1)
PY
  fail "Executor worker check failed. Verify BROWSER_CDP_URL, host-gateway resolution and CDP reachability."
echo "Executor worker reached the configured CDP proxy."
