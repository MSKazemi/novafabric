# MCP Registry metadata (draft)

**Status: draft, not submitted.** `server.json` is the metadata a maintainer would publish to
the [MCP Registry](https://registry.modelcontextprotocol.io) for the
[MCP evidence server](../../docs/integrations/mcp-evidence-server.md). Nothing in this
repository publishes it, and no workflow should: a listing is a manual, owner-approved step with
the registry's own `mcp-publisher` tool, made only after every item in the
[submission checklist](../../docs/integrations/mcp-registry-checklist.md) is checked or
accepted.

It follows the `2025-12-11` `server.json` schema. `tests/docs/test_mcp_registry_draft.py`
keeps it in step with the code:

- it validates, offline, against a vendored copy of that schema
  (`tests/fixtures/mcp_registry/`), and has no field the schema does not declare;
- its description says the server is experimental;
- its `version` is the package version;
- its launch arguments are the options of `nova mcp serve`;
- its name is in the GitHub namespace of the repository owner;
- `README.md` carries the `mcp-name:` marker the registry checks in the PyPI description.

**A version can be listed only if its PyPI description carries that marker.** `0.110.0`
does not, so the first version that can be listed is `0.111.0`, on PyPI since 2026-12-11. The
draft describes `0.119.0`: it lists `--call-timeout`, which `0.110.0` refuses, so it is not valid
for `0.110.0` as written. The release that bumps the version updates it (release process, step 6).
