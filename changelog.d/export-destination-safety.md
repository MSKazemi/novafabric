---
section: Fixed
---

- **`nova export-blob --dest` refuses a URL scheme it does not support** (`gs://`, `S3://`, `az://`, …).
  It used to write a local directory of that name and report the export as done (works today).
- **A second export no longer drops the earlier batch's signed manifest.** When the new batch does not
  list every member of the one at the destination, that manifest is first copied to
  `export-manifest.<sha256>.json`; `nova verify` reads the copy. (works today).
- **`nova lineage emit-openlineage` no longer prints the userinfo, path or query of an HTTP target**
  (works today).
