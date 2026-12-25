---
section: Fixed
---

- **An audit record says who a role was given to, also when the name is masked.** Where part of a
  subject is masked, the record carries `subject_ref`, a keyed reference of the subject.
- Audit records also mask the value after `--auth`, `--cookie`, `--credential` or a bare `password`,
  and read names through more characters that print as nothing.
