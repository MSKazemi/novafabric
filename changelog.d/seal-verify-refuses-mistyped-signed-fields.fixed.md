---
section: Fixed
---

- **A signed proposal or approval with a field of the wrong type is refused instead of ending in a 500** (works
  today). A `policy_version` that is null, a list or a number out of range, a `proposal_digest` that is not an
  object, a payload that is not a JSON object, a policy or envelope nested too deeply, and an environment with a lone
  surrogate raised out of the approval check in `nova serve` and `nova server`, and out of `nova seal verify`. They now
  fail with exit code 3, 5 or 8, and an environment that is not valid Unicode is answered with `?`. The proposal lists
  of both servers answer an empty string for such a field. A `policy_version` of `true` or `1.5`, which was read as
  version 1, is refused too.
  A newer signed proposal whose payload or time cannot be read is no longer passed over for an older approved
  one.
