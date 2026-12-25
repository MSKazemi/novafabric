---
section: Changed
---

- **`nova kg detect`, `attack-path` and `blast-radius` take a run id (works today).** The KG tab showed these
  command lines with a run id, but the commands accepted only a capsule folder, so the copied line failed. The
  id is now looked up as other commands look it up, `detect --baseline` takes one too, and a folder argument
  works as before.
