---
section: Added
---

- **`nova evidence export-selection` hands over some of the runs in scope and says what it leaves
  out (experimental).** The Evidence Bundle carries a signed `selection.json` with the runs it holds
  and the runs it leaves out. `nova verify`, the offline browser verifier, the verify API and the
  dashboard report a PARTIAL hand-over, and fail a list that does not match the signed runs. Earlier
  releases verify a partial bundle without saying it is partial; its `README.md` says it.
  `examples/evidence-handover/` is a synthetic example.
