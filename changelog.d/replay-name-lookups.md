---
section: Added
---

- **A mocked replay reports the name lookups the workload made** (experimental). The optional
  field `replay_contract.network_name_lookups` counts lookups made through Python's `socket`
  module in the replayed process and its observed Python children, and `nova replay` prints the
  number. The names are not recorded. A lookup is not a connection and does not change the fidelity
  verdict. Lookups made inside native code are not seen.
