---
section: Fixed
---

- **`nova export-blob` reports an S3 rejection as a resumable failure instead of a traceback.** When the store refused a
  request (a denied or throttled upload of a new blob, with or without `--worm`, or a refused existence check), the
  `ClientError` escaped the command as a Python traceback. It now prints `Export failed (resumable — re-run to
  finish)` with the store's error code and message, exits 1 and writes no manifest, like every other transport
  failure.
