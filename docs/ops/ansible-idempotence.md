# Ansible role: second-run idempotence check

**Status: experimental, manual trigger only.** The check has been run twice on a
Docker CE 28 test VM and has never reached the playbook, so it has given no result about the
role. The first run stopped in the container's own `apt-get update` (`The repository
'http://archive.ubuntu.com/ubuntu noble InRelease' is not signed`, exit 100); that did not
recur on the second run, so treat it as transient. The second run stopped at the first
converge because the script copied `uv` into the container but not `uvx`, which it then
calls (`exec: "uvx": executable file not found`, exit 127). The script now copies both;
that fix has **not yet been run**. The workflow runs only when started by hand
(`workflow_dispatch`), not on pushes or pull requests. Next: run it once and read the
PLAY RECAP.

`.github/workflows/ansible-idempotence.yml` runs `deploy/ansible/ci/idempotence.sh`. The
script starts a systemd container, applies `deploy/ansible/site.yml` twice, and fails
unless the second run's `PLAY RECAP` shows `changed=0` and `failed=0` for every host.
The static lint and syntax checks stay in `ansible.yml` (works today). Until this job
has a green run, treat the role's "safe to re-run" claim as untested by CI.
