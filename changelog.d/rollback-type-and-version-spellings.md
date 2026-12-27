---
section: Fixed
---

- **`nova rollback` no longer archives one asset type and restores another.** It matched by name
  only. It now changes one type: the type of the `--to` version, else the only type with a version of
  that name in production. When there is more than one, it writes nothing and asks for the new
  `--type` option (`asset_type` in the body of `POST /api/assets/{name}/rollback`). The output, the
  answer and the audit entry show the type. Upgrade step: a script that rolls back a name in
  production under several types must pass `--type`.
- **A version cannot be registered again under another spelling.** `v1.0.0` or `1.0` are refused
  when `1.0.0` is registered or was ever in production, so a production version is not reused and
  `name@1.0` does not come to mean other content. Build metadata (`+…`) still names a separate
  version. Versions already stored under two spellings stay as they are, each found by its exact
  text. A new managed prompt version skips such a number. `name@1.0-rc1` now also finds
  `1.0.0-rc1`; a stored `1.0-rc1.0` is still found first. The dashboard's rollback sends the type
  of the chosen asset.
