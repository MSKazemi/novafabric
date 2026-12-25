---
section: Added
---

- **The Evidence tab shows the media provenance a run recorded (experimental).** Type a run id
  under **Records of a run**, *Media provenance*: the page shows the record that `nova provenance show`,
  `nova provenance output` and `nova provenance watermark show` print. Each bound manifest has
  its stored checks in words (the active manifest resolved or not, the hash binding matched, did
  not match or was not declared, the certificate chain not checked), then the output receipts
  and the watermark claims. The first line says how many bindings failed when they were
  recorded. These are stored results: the page compares nothing again and shows the
  `nova provenance verify` command for that. It reads the run record once and writes nothing.
  On a phone each row stacks. The three commands are counted as on a screen, marked limited, in
  the command coverage; `nova provenance verify` and `nova provenance bind` stay in the CLI.
