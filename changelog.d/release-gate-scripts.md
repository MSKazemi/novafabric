---
section: Fixed
---

- **The pip-audit gate no longer passes an audit that was incomplete.** A report that lists no
  dependency, or one that pip-audit skipped, fails the job.
- **The dashboard API contract check also compares with the highest release tag.** A branch that
  did not contain the latest release was compared with an older one and could pass.
- **The pre-push hook refuses untracked files under `src/`, `tests/` and `scripts/`.** The tests
  read them although the push does not contain them.
