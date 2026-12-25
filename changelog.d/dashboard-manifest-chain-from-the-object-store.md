---
section: Fixed
---

- **The dashboard shows the manifest chain that the object capsule store writes.** It looked for files that
  nothing writes, so it said there were no entries for a store that held them.
  `GET /api/storage/manifest-chain` now reads the store that `NOVA_OCS_BACKEND` names (`s3`, `minio` or
  `ceph_rgw`), with `tenant`, `run_id`, `version` and `operation` for each entry. It does not check the links
  between records. Where it cannot read a chain it says so (`available: false`) and does not report an empty
  one. `GET /api/storage/stats` no longer reports 0 chunks when it found no chunk files, and the Storage tab
  says which store each line is about.
