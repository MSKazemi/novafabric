---
section: Fixed
---

- **The Storage views say who writes the object store.** Both views of the manifest chain now say that no
  `nova` command writes it: it is written by Python code that calls `ObjectCapsuleStore.put_capsule()`. The
  Infra card no longer says that `nova capture` uses the object store, or that setting
  `NOVA_OBJECT_STORE_PATH` enables a local store.
