---
section: Added
---

- **An evaluation gate that refuses a promotion is recorded in the audit log** (works today). The policy decision is
  logged before the evaluation and significance gates run, so their refusal left only a `policy.allow`
  entry. They now append `promote.refused` with the gate, the target status, the reason and the
  policy `decision_id`.
