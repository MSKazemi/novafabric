---
section: Fixed
---

- **`nova backup create` says when the capsule store beside the home is left out (works
  today).** If `<home>/../capsules` holds capsules the set does not carry (the single-host unit
  and container layouts, run from a shell without `NOVAFABRIC_CAPSULE_DIR`), the coverage table
  names it. Nothing is included or moved automatically. The image's dashboard mode now also
  exports `NOVAFABRIC_CAPSULE_DIR=/data/capsules` (unless set), so commands it starts use the
  store it serves, without Compose too.
