---
section: Changed
---

- **`POST /api/compliance/audit/bundle` answers differently.** It answers 409 for a capsule
  whose seal fails verification or that holds a linked file (it answered 200). The archive holds
  the capsule files as `capsules/<id>/<path>`, as `nova audit bundle` writes them (it used a flat
  `evidence/` folder). The answer also lists the report's `findings`.
- **Evidence exports over HTTP say what the seal does not cover.** `POST /api/evidence/{run_id}`
  and `/v0/evidence` answer with `seal_notes`, the lines `nova export-evidence` prints, such as
  a redaction check skipped under `allow_unsafe_skips`.
