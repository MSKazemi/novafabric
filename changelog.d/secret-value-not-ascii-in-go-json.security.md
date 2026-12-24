---
section: Security
---

- **A secret value with a character that is not ASCII is masked in JSON inside JSON too.** `nova capture` masks a
  command's secret values in what its submit client prints. It now also finds such a value in JSON kept as a string in
  other JSON when the client writes it the way Go programs do. Capsules already written are not changed.
