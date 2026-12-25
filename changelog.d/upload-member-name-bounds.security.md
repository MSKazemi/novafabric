---
section: Security
---

- **Capsule uploads are bounded in the names they carry (works today).** `POST /v0/capsules` refuses
  with 422 a member name of more than 4,096 characters or 32 path segments, and an archive that names
  more directories than `server.ingest.zip_max_entries` (10,000 by default). **To upgrade:** an archive
  past these limits was accepted before; flatten its folders before you upload it.
