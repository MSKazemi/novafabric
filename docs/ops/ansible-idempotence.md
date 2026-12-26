# Ansible role: second-run idempotence check

**Status: experimental, manual trigger only.** On GitHub Actions it has run twice, both on
2026-12-18 and both passing: Ubuntu 24.04 and Debian 13, installing 0.114.0. Before that, the
check was run five times on a
Docker CE 28 test VM. The fifth run was the first to pass: run 1 converged
(`changed=16 failed=0`) and run 2 reported `changed=0 failed=0` on ansible-core 2.22.0. The first run stopped in the container's own `apt-get update` (`The repository
'http://archive.ubuntu.com/ubuntu noble InRelease' is not signed`, exit 100); that did not
recur on the second run, so treat it as transient. The second run stopped at the first
converge because the script copied `uv` into the container but not `uvx`, which it then
calls (`exec: "uvx": executable file not found`, exit 127). The third run had no UTF-8 locale in
the container (`Ansible requires the locale encoding to be UTF-8`). The fourth ran the playbook
through install, configuration, both migrations and the readiness wait, then failed at the
backup-timer task: the script passed `novafabric_backup_timer_enabled=false` as text, which
ansible-core 2.22 rejects as a conditional. The script now passes typed JSON, the role casts
its booleans with `| bool`, and the script copies both binaries and sets the locale. With
those fixes the fifth run passed. On the same container, `-e novafabric_backup_timer_enabled=false`
passed as plain text, as the README tells an operator to, left no backup timer and stayed
idempotent (`changed=0`), and `=true` installed and enabled the timer. A later run, on a separate VM, failed again in apt's signature check (`noble-security InRelease ... not signed`)
after the job had passed three times, so that failure is intermittent. The script now waits for
systemd to settle before apt and retries the install once. Two runs on separate VMs then passed and
never took the retry; that is consistent with the fix but does not prove it, since the failure
hit 2 of the first 5 runs.
A few passing runs are
not a trend: the job stays experimental and manual-only until it has passed repeatedly. The workflow runs only when started by hand
(`workflow_dispatch`), not on pushes or pull requests. Next: run it again, then decide whether to let it run on pull requests that touch `deploy/ansible/`.

`.github/workflows/ansible-idempotence.yml` runs `deploy/ansible/ci/idempotence.sh`. The
script starts a systemd container, applies `deploy/ansible/site.yml` twice, and fails
unless the second run's `PLAY RECAP` shows `changed=0` and `failed=0` for every host.
The static lint and syntax checks stay in `ansible.yml` (works today). This job does not run
on pull requests, so a later change to the role is untested until someone starts it.

## What the check proves

| Check | Label |
|---|---|
| The second `site.yml` run reports `changed=0`, `failed=0` and `unreachable=0` | experimental: passed on test VMs and on GitHub Actions (above), manual only |
| The second run keeps a marker file planted in the data home, the token the server generated on first start, `secrets.env`, and the service's main PID (a restart would change it); `/readyz` still answers | experimental: passed on test VMs (installing 0.111.0) and on GitHub Actions (installing 0.114.0), both on 2026-12-18 |

The preservation check covers the SQLite backend only (the script sets `novafabric_backend`
to `sqlite`) and does not run the upgrade or restore playbooks.

## Tested distributions

The role itself needs systemd, Python 3.12 or newer and `ansible-core` 2.16 or newer on the
controller (see the [role README](../../deploy/ansible/README.md#requirements)). Which
distributions CI has actually applied it to:

| Distribution (container image) | Status |
|---|---|
| Ubuntu 24.04 (`jrei/systemd-ubuntu:24.04`) | experimental: the idempotence job's default; checked by the idempotence script on 2026-12-18 |
| Debian 13 (`jrei/systemd-debian:13`) | experimental: checked by the idempotence script on 2026-12-18; not a support promise beyond that |
| Anything else (other Ubuntu or Debian releases, RHEL-family) | not tested; override `novafabric_os_packages` and `novafabric_python` at your own risk |

The 2026-12-18 runs installed 0.111.0 (test VMs) and 0.114.0 (GitHub Actions). The script now
installs 0.124.0 by default, and that default has not been run yet.

The container is a systemd container, not a full VM: it shares the host kernel and cgroups
and does not exercise the unit's sandboxing the way a real host does. To run the other
image, start the job by hand and pick it in the `image` input.

## Still open (public issue #235)

Not part of this check, and not done: wrapping the Compose release bundle (the role installs
from PyPI into a virtualenv), running the job on pull requests,
and a Molecule job. These are **planned**, not available today.
