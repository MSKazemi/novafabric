---
section: Added
---

- **`nova diff` says when a skill file differs between two runs (experimental).** It compares the file
  digests that `record.skill` wrote, so a file edited under the same registry version is now visible. A
  file without a digest in either run is "not known", never the same or changed. This is information
  (`skill_files` in `json`) and changes no count, verdict or exit code.
