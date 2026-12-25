---
section: Changed
---

- **The rule for a held capsule is stated in the glossary and tested for every limit** (experimental). A command that
  only adds a file or appends a record runs; one that would replace a file of the capsule is refused and writes
  nothing. The default exports, `energy attest`, `eval import-inspect`, `ledger anchor`, `comment add` and
  `validate --schemas --write` are now each tested under a legal hold, an unreadable hold ledger, a WORM lock and an
  unreadable WORM database. No command behaves differently.
