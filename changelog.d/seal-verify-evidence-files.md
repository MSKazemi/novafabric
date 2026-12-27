---
section: Security
---

- **`nova seal verify` checks the evidence files.** The maker-checker check compared only
  `capsule.yaml` with what the proposer signed, so it passed after files listed in its
  `evidence_digests` had been changed or removed. It now hashes each listed file again and exits 10,
  naming the files; a file that a `*_ref` field names and that was added after capture fails too. The
  seal routes of `nova serve` and `nova server`, the promotion dossier and
  `nova export-model-independence` use the same check. When `capsule.yaml` lists no files, the result
  says `evidence files not checked` in place of saying nothing. `nova seal propose` refuses a capsule
  whose files are not as listed.

  Upgrade step: verify your approved capsules once after upgrading. A never-sealed capsule that an
  earlier release redacted now exits 10: run `nova redact` on it again, then propose and approve it
  again. A capsule redacted more than once, or changed by something else as well, cannot be brought
  up to date this way.
