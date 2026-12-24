---
section: Added
---

- **A weekly job runs the Pydantic AI tests against its latest stable release** (experimental).
  `optional-integrations.yml` runs the tool seam probe, the capture and mocked replay tests and the
  streaming tests, so a release that changes the seam is noticed. It is not a required check
  ([CI workflows](docs/ci.md)).
