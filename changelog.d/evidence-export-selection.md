---
section: Added
---

- **`nova evidence export-selection` hands over some of the runs in scope and says what it leaves
  out (experimental).** The Evidence Bundle carries `selection.json`: the runs it holds, the runs
  it leaves out and the counts, covered by the bundle's signature. `nova verify`, the offline
  browser verifier, the verify API (`scope_note`) and the dashboard (after **Verify**, also in the
  Evidence list) report a PARTIAL hand-over, and fail a list that does not match the signed runs.
  `nova verify` also says when a bundle is an evidence-cart set. Bundles without the file verify as before. Earlier releases verify a partial
  bundle without saying it is partial; its `README.md` says it. `--exported-by` and `--authority`
  record the exporter's own words, shown as "stated by the exporter, not checked".
  `examples/evidence-handover/` is a synthetic hand-over, checked as the reviewer would.
