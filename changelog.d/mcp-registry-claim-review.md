---
section: Changed
---

- **MCP Registry metadata draft reviewed against v0.113.0** (#248; nothing was submitted). The draft
  now says in its description that the server is experimental, and uses `placeholder` for the
  `--scope` argument: it had `valueHint`, which the `server.json` schema declares only for positional
  arguments. A test validates the draft offline against a vendored copy of the schema, and tests keep
  the versions stated in `README.md` and `llms.txt` equal to the package version. The client guide
  now says its Python script needs MCP SDK 1.x (`mcp>=1.30,<2`); with 2.x it fails.
