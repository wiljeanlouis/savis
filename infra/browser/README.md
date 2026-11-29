# Production Chrome on Debian 13

SAVIS Executor uses a persistent host browser. The systemd services start at
boot independently of application releases and desktop logins.

| Unit | Role |
| --- | --- |
| `savis-xvfb.service` | Runs display `:99` at `1920x1080x24` as `savis`. |
| `savis-chrome.service` | Starts after Xvfb and runs Chrome as `savis` with loopback CDP on `127.0.0.1:9222`. |
| `savis-cdp-proxy.service` | Starts after Docker and Chrome. Relays `172.17.0.1:9223` to `127.0.0.1:9222` via socat. |
| `savis-vnc.service` | Starts after Xvfb and lets operators access display `:99` through loopback port `5901`. |

The Compose worker uses `BROWSER_CDP_URL=http://host.docker.internal:9223`.
Docker's `host-gateway` mapping resolves that name to `172.17.0.1` on the
production host. The deployment script checks the browser services and
proxy with bounded probes. Browser failures produce deployment warnings.

## Capture the running configuration first

**These are candidate units.** The running production definitions were
unavailable when the templates were written. Compare all four base units
and drop-ins before installing on an existing host:

```bash
sudo systemctl cat savis-xvfb.service
sudo systemctl cat savis-chrome.service
sudo systemctl cat savis-cdp-proxy.service
sudo systemctl cat savis-vnc.service
sudo systemctl show --property=FragmentPath,DropInPaths \
  savis-xvfb.service savis-chrome.service savis-cdp-proxy.service savis-vnc.service
```

Reconcile differences in executable paths, Chrome flags, environment, X11
authorization, dependency and restart rules, and listener bindings. Confirm
the Docker bridge address, worker host-gateway mapping, and firewall rules.
Keep a private copy of the existing unit files and drop-ins for rollback.
Review captured configuration for secrets before sharing it.

## Install and validate

1. On Debian 13, verify Docker Engine and the `savis` account are present.
   For a new host, install Google Chrome stable separately and install the
   Debian packages below. Use the established Chrome package and version on
   an existing host.

   ```bash
   sudo apt-get install xvfb x11-utils socat x11vnc curl iproute2
   ```

2. Keep the existing profile at
   `/home/savis/.local/share/savis/maxi-cdp-profile` and the existing VNC
   password at `/home/savis/.vnc/savis-test.pass`. On a fresh host, restore
   the profile as `savis` from a trusted backup and provision the VNC
   password interactively as `savis` using
   `x11vnc -storepasswd /home/savis/.vnc/savis-test.pass`. Create the private
   `.vnc` directory first and keep the password file readable only by its owner.
3. From a trusted checkout or extracted release, verify and install the units.

   ```bash
   sudo systemd-analyze verify infra/browser/systemd/*.service
   sudo ./infra/browser/install.sh
   ```

   The installer verifies the templates, copies changed files to
   `/etc/systemd/system`, reloads systemd, and enables all four units for boot.
   It leaves running processes in place. Changes apply on the next service
   start, including a reboot. Installing packages and applying unit changes
   are separate operations.
4. For a new host, explicitly start the services. For an existing host, use
   the maintenance procedure below when the running configuration needs changes.

   ```bash
   sudo systemctl start savis-xvfb.service savis-chrome.service savis-cdp-proxy.service savis-vnc.service
   sudo ./infra/browser/validate.sh
   ```

5. After the normal application deployment, rerun the validator with the
   Executor worker running. It autodetects the worker in Compose project
   `savis` or accepts its container name or ID as an argument. If no worker
   is running and no argument was supplied, a successful host check prints a
   warning and exits zero. A failed host check or a failed worker probe exits
   nonzero. The worker probe reads CDP metadata without opening a browser session.

## Maintenance and rollback

Let in-flight scraping finish and pause the Executor worker before
interrupting Chrome or Xvfb. If configs differ, schedule a maintenance window
and take a private profile backup with Chrome stopped before applying changes.
To apply a change to the whole browser stack, explicitly stop and start the
four services:

```bash
sudo systemctl stop savis-cdp-proxy.service savis-vnc.service savis-chrome.service savis-xvfb.service
sudo systemctl start savis-xvfb.service savis-chrome.service savis-cdp-proxy.service savis-vnc.service
sudo ./infra/browser/validate.sh
```

A Chrome restart interrupts browser sessions. An Xvfb restart also disconnects
VNC. Resume the worker and rerun validation to exercise the container path.
For a proxy-only or VNC-only change, restart just the affected service.

If the new units fail validation, restore the saved units and drop-ins, run
`sudo systemctl daemon-reload`, and repeat the stop/start and validation
sequence. Restore profile data only if necessary, with Chrome stopped. Keep the
current profile separately before restoring so newer authentication state can
be recovered. The existing production backup is
`/var/backups/savis/maxi-cdp-profile-before-xvfb.tar.gz`; the installer leaves
it untouched.

## VNC and troubleshooting

Tunnel VNC over SSH and connect Remmina using VNC to `127.0.0.1:5901`:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5901:127.0.0.1:5901 savis@production-host
```

CDP can control the authenticated browser. Keep Chrome on loopback, restrict
proxy access to the intended Docker traffic with host firewall rules, and keep
VNC on loopback. Restrict host shell access to trusted users. The profile
contains persistent authentication state. Keep it, its backups, and the VNC
password outside Git.

```bash
systemctl status savis-xvfb.service savis-chrome.service savis-cdp-proxy.service savis-vnc.service
sudo journalctl -b -u savis-xvfb.service -u savis-chrome.service -u savis-cdp-proxy.service -u savis-vnc.service -n 100
sudo ./infra/browser/validate.sh
```

- If X11 is unavailable, check for an existing display `:99` and review Xvfb logs.
- If only the proxy fails, check Docker's bridge IP and listener binding.
- If only the worker probe fails, check its `BROWSER_CDP_URL`, host-gateway
  mapping, and host firewall. The probe sends a localhost Host header because
  Chrome can reject discovery requests with a non-local hostname.
- If VNC fails, check the password file permissions, X11 availability, and the
  SSH tunnel. Preserve the profile while investigating authentication failures.
