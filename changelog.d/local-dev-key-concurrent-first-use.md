---
section: Fixed
---

- **Collector processes that start together no longer create several local dev keys (experimental).** With
  `local_wal: true` or `novafabric-verifier --local-wal` and an empty `~/.novafabric/dev-keys/`, each
  process generated a key of its own: they signed with different keys, and every later start failed with
  "multiple dev key PEM files found". A new key is now always `dev-key.pem`, which only one process can
  create, and the others load it. An existing `<key-id>.pem` is still used. If a directory already holds
  several keys, remove all but one by hand.
