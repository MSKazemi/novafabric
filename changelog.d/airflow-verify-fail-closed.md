---
section: Fixed
---

- **The experimental Airflow `NovaVerifyOperator` fails closed in two more cases.** A reference
  whose capsule directory was made for another run or try is now `INVALID`, even under the same
  `capsule_root`. An empty `ca_bundle` is refused instead of accepting any signer.
