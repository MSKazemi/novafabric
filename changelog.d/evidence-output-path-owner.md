---
section: Security
---

- **The evidence export writes into the evidence folder only under the exported run's own name.**
  The list, detail and download routes find a bundle by its file name, so an `output_path` of
  `POST /api/evidence/{run_id}` inside the evidence folder is now refused with 409, and nothing is
  written, unless its file name is `<run_id>.zip` and no folder under the evidence folder on the way
  ends in `.zip`. A script that saved bundles there under another name must use that name, or a path
  outside the evidence folder, such as `$NOVAFABRIC_HOME/exports`. Files already there are not
  changed.
