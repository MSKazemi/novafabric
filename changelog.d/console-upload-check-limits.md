---
section: Changed
---

- **The checks of an uploaded file limit every list and object, and say whether the signature matches your key
  (experimental).** No list or object in a request or an uploaded file holds more than 10,000 items; over that
  the answer is **413**. The signed payload inside the statement of `evidence-runai-verify` is read by the same
  rules as the upload. `eval-dataset-version-verify` and `evidence-runai-verify` say in `warnings` whether what
  was signed matches the key you sent. See
  [the API reference](docs/api-reference.md#checks-on-uploaded-files-experimental).
