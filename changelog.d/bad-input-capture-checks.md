---
section: Fixed
---

- **`nova capture` checks its masker names and the asset registry before it writes** (works today). An empty `--masker`
  exits 2. A registry that cannot be read exits 2 with `--require-asset-status` or `--require-registered`, and is a
  warning with `--warn-if-asset-status` alone. An unmet requirement no longer leaves an empty capsule directory.
- **The warning for an unregistered `--asset` says that `--require-asset-status` was not enforced** (works today). The
  capture still continues; `--require-registered` refuses it.
