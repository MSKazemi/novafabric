---
section: Fixed
---

- **The console's `ledger status` read holds a run to the record limits of `ledger verify`.** A run over 200,000
  records is answered 413 before a chain is built; run `nova ledger status` on the server host instead. The read also
  stops at its time limit between streams, and a credential below `admin` gets stream file names cleaned, as in
  other console reads.
- **`pii status` stays quick for a run with many data subjects.** Its time now grows with the number of redacted
  fields. The output is unchanged.
