---
section: Fixed
---

- **Ansible single-host role: a package mirror URL with a user name or password is no longer
  printed by the install task.** The task's output is hidden in that case, so run `pip` by hand
  to see why an install from such a mirror failed.
