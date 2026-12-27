---
section: Security
---

- **`nova seal verify` checks the evidence files.** The maker-checker check compared only
  `capsule.yaml` with what the proposer signed, so it passed after files listed in its
  `evidence_digests` had been changed or removed. It now hashes each listed file again and exits 10,
  naming the files; a file that a `*_ref` field names and that was added after capture fails too. The
  seal routes of `nova serve` and `nova server`, the promotion dossier and
  `nova export-model-independence` use the same check. When `capsule.yaml` lists no files, the result
  says `evidence files not checked` in place of saying nothing.

  Upgrade step: a capsule whose files were rewritten after capture, for example by `nova redact` on a
  capsule that was never sealed, now exits 10 although its `capsule.yaml` is unchanged, and proposing
  it again does not help. Verify your approved capsules once after upgrading.
