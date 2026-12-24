---
section: Fixed
---

- **Masking a tool argument that holds many secrets takes linear time (works today).** The whole string was copied for
  each secret in it, so a 300,000-character argument of short URLs with passwords took about 10 seconds of CPU. The
  masked text is unchanged. The [list of what the scanner does not detect](docs/architecture/run-capsule.md) now names
  two partly encoded URL forms whose password stays readable.
