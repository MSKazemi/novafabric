---
section: Changed
---

- **A capture reads the metadata of each installed package once instead of twice** (works today). The
  package list in `env.lock` is unchanged; making it takes about half the time.
