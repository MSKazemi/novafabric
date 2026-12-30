---
section: Fixed
---

- **Readers of model records no longer fill in what an imported record leaves out** (experimental). A replay
  attestation reports the responding model as `unknown` instead of naming the requested one. A mocked
  replay no longer says the model differs from a record that names none; it reports the request as not
  checked. `nova export-adverse-action` and `nova export-cat` report `partial`, not `complete`, for a model
  call whose record lacks the model (for adverse action, also the request or the reply). `nova drift collect`
  counts an imported call that reports no model or usage as a call, not as zero calls; the query index is
  rebuilt on first use.
