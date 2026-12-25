---
section: Security
---

- **More commands leave the files of a capsule under a legal hold or WORM lock as they are** (experimental).
  Refused with exit 2 and nothing written, when the file is already in the capsule: `nova eval card sign`
  without `--out`, `nova pricing add`, the default files of `nova incident export` and
  `nova promote direct --slsa-provenance` (the asset is not promoted), and the `.dsse.json` or
  `.mldsa.json` file that `nova export-evidence` writes beside `--output`, and the `.seal.json` file
  beside the `--output` of `nova subject-proof`. A link that has the `.mldsa.json` or `.seal.json` name
  is kept too, wherever it leads. Over HTTP, an `output_path`, `db_path` or `target_db` that names such
  a file answers 409.
- **A hold id with a lone surrogate, in a ledger edited by hand, no longer breaks the list of holds.**
  `GET /api/holds` and a refused `POST /api/aibom/generate` answered 500; the character is now shown
  escaped. The hold counted before and still does.
