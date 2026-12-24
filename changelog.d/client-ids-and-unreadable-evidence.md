---
section: Fixed
---

- **The Python client no longer reports success for an id of `""`, `"."` or `".."`** (experimental).
  Such a `run_id` or `asset_id` dropped out of the URL path, so `get_capsule` and `get_asset` could
  return an empty record. They now raise `NovaFabricConfigError` and send nothing. A body that
  cannot be decoded now raises `NovaFabricTransportError`, and a URL `httpx` cannot parse raises
  `NovaFabricConfigError`, not a raw `httpx` error. `upload_capsule(Path(".."))` packs the directory
  under its real name, where the server used to refuse the upload.
- **The MCP evidence server says when it could not examine a capsule or bundle** (experimental).
  A permission or I/O error was answered `capsule_not_found` or `bundle_not_found`; it is now
  `capsule_unreadable` or `bundle_unreadable`.
