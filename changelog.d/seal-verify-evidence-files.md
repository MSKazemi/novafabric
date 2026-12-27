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

  Upgrade step: verify your approved capsules once after upgrading. A never-sealed capsule whose
  listed files a command of an earlier release rewrote now exits 10, although nobody tampered with it:

  - after `nova redact`: run it again, check the files and `unsafe_skips` it names, then propose and
    approve again. This does not work for every capsule, for example one redacted more than once.
  - a copy written by `nova migrate`: migrate the unchanged source again.
  - after `nova validate --schemas --write`, `nova export-c2pa` over a provenance marker, or the
    energy, score, asset-record, facet and lineage writers on a finished capsule: **no command repairs
    it**, `nova redact` included. Restore the capsule from a copy made before, or capture the run
    again.

  The upgrade guide has the same list.
