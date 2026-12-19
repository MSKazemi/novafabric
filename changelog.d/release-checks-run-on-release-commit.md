---
section: Fixed
---

- **Every mandatory release check now runs on the release commit by itself.** `collector-ci`,
  `npm-audit` and the MetadataStore security gate are path-filtered, and a version bump touched
  none of their paths, so the release gate found no run and blocked publishing until someone
  started them by hand. A push to `main` that changes `pyproject.toml` or `docs/releases/` now
  starts them too.
