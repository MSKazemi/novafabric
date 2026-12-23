---
section: Added
---

- **`nova doctor --troubleshoot` (experimental) says what is known and what to do next.** It
  checks storage, the `serve` extra, a local `nova serve` on its default port and the seal
  config, offline, and prints no paths, values or error text.
- **`nova support-bundle` lists its files before writing them.** `--dry-run` stops after the
  list and writes nothing; `--confirm` asks first, and no answer means no.
