---
section: Fixed
---
- The dashboard API's capsule validation, classification and safety-case answers now say when
  the capsule's seal does not verify (new `seal_status` and `seal_reason` fields), and
  validation is no longer `valid` then. A safety case, from the API or `nova safety-case
  build`, supports no claim from such a capsule.
