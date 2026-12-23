---
section: Fixed
---

- **The HPC Ansible playbook's settings now reach the Slurm scripts (experimental).** It failed
  on a missing `env.j2`, and `prolog.sh` and `epilog.sh` read no settings file; both now read
  the `/etc/novafabric/env` the playbook writes. The epilog wrapper in `deploy/hpc/README.md`
  ran a path the install steps never create, which would make Slurm drain the node.
