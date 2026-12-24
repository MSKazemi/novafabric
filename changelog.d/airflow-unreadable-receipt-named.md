---
section: Changed
---

- **The Airflow completeness gate names the receipt it cannot read (experimental).** The finding
  `unreadable_receipt` has a new `detail` with up to three file names and the note that they may
  belong to another DAG run, deployment or owner; `require_pass` puts it in its message. The verdict
  is still `UNKNOWN`. A finding's `to_dict()` form has the new key `detail`, null for other reasons.
