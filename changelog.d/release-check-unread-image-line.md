---
section: Fixed
---

- **The post-publication check no longer skips a chart image line it cannot read.**
  `verify-release.yml` compares the images the published chart renders with the checked image
  digest. A rendered `image:` line in a form it did not parse was ignored; it now fails the run.
