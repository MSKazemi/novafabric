---
section: Fixed
---

- **A new conversation turn id must be an opaque identifier** (experimental). `turn_id` and
  `parent_turn_id` accepted any text that was not empty, also an e-mail address, and
  `nova hitl thread show` printed it. Building a turn with `novafabric.hitl` now raises `TurnIdError`
  when either holds an `@` or whitespace, or is longer than 256 characters; the error does not repeat
  the value. If your code uses such ids, replace them with a counter or a random id. Threads already
  stored read as before ([what a record holds](docs/human-oversight.md)).
