---
section: Fixed
---

- **The up-front replay checks no longer take minutes on a capsule with many records (works
  today).** Recovering tool results from recorded model requests, nested-call coverage and
  `allow: false` overrides now read the records once, so `nova replay` and the MCP server's
  `replay_support` answer quickly; before, one call could hold the server past its time limit and
  leave every tool `busy`. `replay_support` answers `unknown` (`input_too_large`) when more than
  1,000,000 record pairs would have to be compared.
- **A `command` in `capsule.yaml` that is not a list of arguments is refused with a reason.** A
  number or a boolean there was an `internal_error` in `replay_support` and a traceback in
  `nova replay`.
- **A lone surrogate in recorded tool arguments no longer stops the replay checks** (it was an
  `internal_error` in `replay_support` on a capsule with proxy and in-process records).
