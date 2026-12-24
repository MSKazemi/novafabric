---
section: Security
---

- **`nova serve` shows why a capsule was left unsealed to `admin` only** (works today). `metadata.finalization_error`
  can name any file of the server, such as the full path of `novaseal.yaml`. `GET /api/runs/{run_id}`,
  `GET /api/runs/{run_id}/file/capsule.yaml` and `POST /api/compliance/export/rocrate` gave it to every token; below `admin` they now answer a fixed text in its
  place. The field stays, the stored capsule is unchanged, and the answers to `admin` are the same. A downloaded
  Evidence Bundle still holds the manifest as it was written, because its digests cover it.
