---
section: Changed
---

- **Every replay says what the capsule's seal is.** `--mode forensic`, `semantic` and `exact`
  (and their dry runs) now record `capsule_seal` and `nova replay` prints it, so the dashboard
  replay routes and `POST /v0/replays` report it too. These modes refuse nothing and keep their
  exit code. `mocked` and `intervention` refuse a seal that does not verify, as before.
