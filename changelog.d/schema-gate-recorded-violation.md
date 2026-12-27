---
section: Fixed
---

- **`nova validate --schemas --fail-on-schema-violation` counts a violation the capsule
  records.** When a verdict recorded at capture cannot be checked again, the gate exits `1`
  and the report counts such records. A schema that cannot be resolved, with no recorded
  violation, is reported and still exits `0`.
