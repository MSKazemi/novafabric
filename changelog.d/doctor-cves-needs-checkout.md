---
section: Fixed
---

- **`nova doctor --check-cves` without a snapshot now says where the builder script is.** It already
  failed; the message and `--help` now also say that nothing was checked and that
  `scripts/build_advisory_snapshot.py` needs a source checkout, as it is not in the installed package.
