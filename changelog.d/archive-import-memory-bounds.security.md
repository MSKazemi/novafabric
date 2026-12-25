---
section: Security
---

- **Archives from others can no longer use far more memory than their size suggests** (works today), in the
  readers named here.
  - An upload to `POST /v0/capsules`, a session bundle (`nova session verify-bundle` and `import`), an
    Inspect `.eval` log and a capsule archive for the knowledge graph (the last two in Python only) are
    read only when their members are stored or deflated (`.eval` also Zstandard). A bzip2 or LZMA member is
    refused, because some Python releases inflate one whole, whatever the limits. NovaFabric never wrote such
    members. **To upgrade:** if another tool compressed an archive that way, compress it again with deflate.
  - `nova import` limits the extended tar headers of an archive together, not only each one, and refuses
    sparse entries, with the advice to pack the archive again without them. It refuses a
    manifest of more than 8,000,000 JSON values before it parses it, and lists at most 20 schema violations in the receipt.
  - The Inspect importers refuse a document of more than 16,000,000 JSON values before they parse it.
- **`nova session verify-bundle` reports a damaged or encrypted member as a problem** (works today). It
  ended in a traceback.
