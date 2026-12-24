---
section: Fixed
---

- **`api/openapi.yaml` states the release it belongs to.** `scripts/gen_openapi.py` took the
  version from the installed package, so a virtualenv synced before the last release wrote an old
  number into the spec. It now reads `pyproject.toml`, and a test fails when the two differ.
