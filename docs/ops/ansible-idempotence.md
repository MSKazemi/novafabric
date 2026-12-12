# Ansible role: second-run idempotence check

**Status: experimental, manual trigger only.** The check has been run five times on a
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
One passing run on one
VM is not a trend: the job stays experimental and manual-only until it has passed repeatedly. The workflow runs only when started by hand
(`workflow_dispatch`), not on pushes or pull requests. Next: run it again, then decide whether to let it run on pull requests that touch `deploy/ansible/`.

`.github/workflows/ansible-idempotence.yml` runs `deploy/ansible/ci/idempotence.sh`. The
script starts a systemd container, applies `deploy/ansible/site.yml` twice, and fails
unless the second run's `PLAY RECAP` shows `changed=0` and `failed=0` for every host.
The static lint and syntax checks stay in `ansible.yml` (works today). Until this job
has a green run, treat the role's "safe to re-run" claim as untested by CI.
