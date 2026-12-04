#!/usr/bin/env bash
set -euo pipefail

fail() { echo "Browser install: $*" >&2; exit 1; }

[[ $# -eq 0 ]] || fail "Usage: sudo $0"
[[ "${EUID}" -eq 0 ]] || fail "Run this installer with sudo."
# shellcheck disable=SC1091
source /etc/os-release
[[ "${ID:-}" == debian && "${VERSION_ID:-}" == 13 ]] || fail "Debian 13 is required."
id savis >/dev/null 2>&1 || fail "The savis account must already exist."

for command in cmp curl docker dpkg-query install runuser ss systemctl systemd-analyze timeout; do
  command -v "${command}" >/dev/null || fail "Missing command: ${command}"
done
for package in xvfb x11-utils socat x11vnc; do
  [[ "$(dpkg-query -W -f='${db:Status-Status}' "${package}" 2>/dev/null)" == 'installed' ]] ||
    fail "Install the Debian package ${package} first."
done
for executable in Xvfb xdpyinfo google-chrome socat x11vnc; do
  [[ -x "/usr/bin/${executable}" ]] || fail "Missing executable: /usr/bin/${executable}"
done
[[ "$(systemctl show --property=LoadState --value docker.service)" == loaded ]] ||
  fail "Docker Engine must provide docker.service."

profile=/home/savis/.local/share/savis/maxi-cdp-profile
password=/home/savis/.vnc/savis-test.pass
runuser -u savis -- test -d "${profile}" &&
  runuser -u savis -- test -w "${profile}" &&
  runuser -u savis -- test -x "${profile}" ||
  fail "Provision a writable Chrome profile directory for savis at ${profile}."
runuser -u savis -- test -f "${password}" &&
  runuser -u savis -- test -r "${password}" ||
  fail "Provision a readable VNC password file for savis at ${password}."

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
units=(savis-xvfb.service savis-chrome.service savis-cdp-proxy.service savis-vnc.service)
sources=()
target=/etc/systemd/system
for unit in "${units[@]}"; do
  sources+=("${script_dir}/systemd/${unit}")
  [[ ! -L "${target}/${unit}" ]] || fail "Review the existing symlink at ${target}/${unit} before installing."
done
systemd-analyze verify "${sources[@]}" || fail "Unit verification failed. No units were copied."

for unit in "${units[@]}"; do
  if ! cmp -s "${script_dir}/systemd/${unit}" "${target}/${unit}"; then
    install -o root -g root -m 0644 "${script_dir}/systemd/${unit}" "${target}/${unit}"
    echo "Installed ${target}/${unit}"
  fi
done
systemctl daemon-reload
systemctl enable "${units[@]}"
echo "Browser units are enabled. Start or restart services explicitly using infra/browser/README.md."
