---
section: Fixed
---

- **The dashboard no longer says its dry-run policy check reports which tool calls would be
  blocked.** It runs `--mode forensic --dry-run`, which marks every recorded call `MOCK`; use
  `nova replay --dry-run` to see what a mocked replay would refuse. The *Mocked — permissive*
  card now also says that an unmatched tool declared with mutation class `none` runs live
  without an `--allow-*` flag.
