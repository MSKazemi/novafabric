---
section: Security
---

- `NOVA_CAPTURE_LEVEL=air_gapped` no longer contacts public Sigstore's timestamp authority when a TSA
  URL names it; capsules are sealed without a timestamp. The [air-gapped guide](docs/ops/air-gapped-install.md)
  now states the exact scope: the level is not a network block, and other configured endpoints are still
  contacted.
