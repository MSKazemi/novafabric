# MCP Registry submission checklist

**Status: planned.** The [MCP evidence server](mcp-evidence-server.md) is **not** listed in the
MCP Registry or any other server directory, and nothing in this repository submits it. This page
lists what must be true before a listing is made, and records each claim review below with the
date and the evidence. A submission is a manual, owner-approved step; no workflow publishes
registry metadata automatically, and none should.

The metadata a listing would use is drafted in
[`integrations/mcp-registry/server.json`](../../integrations/mcp-registry/server.json)
(`2025-12-11` schema). `tests/docs/test_mcp_registry_draft.py` keeps it in step with the code and
validates it, offline, against a vendored copy of that schema.

The registry's own requirements are in its
[quickstart](https://modelcontextprotocol.io/registry/quickstart),
[package types](https://modelcontextprotocol.io/registry/package-types) and
[official registry requirements](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/server-json/official-registry-requirements.md)
pages. Re-read them before submitting, because they change. The items below were last checked
against them on 2026-12-07.

**Re-checked on 2026-12-18 against the released `0.113.0`** (nothing was submitted). The ticks in
sections 1 to 5 are for this version; a later release needs the same checks again.

- The wheel checked is the `v0.113.0` wheel whose SHA-256 (`f428a4ed…df6bb1`) is the one in the
  GitHub Release's `release-manifest.json`, installed offline into a new Python 3.12 environment
  on Linux. The PyPI upload is built by its own workflow and was not downloaded for this review.
- The `2025-12-11` schema was fetched again. The registry's changelog still lists it as the newest
  released schema.
- Two corrections to the draft: `valueHint`, which the schema declares only for positional
  arguments, was on the named `--scope` argument (now `placeholder`), and the description did not
  say that the server is experimental.

**Re-checked on 2026-12-12 against the released `0.112.0`** (nothing was submitted):

- The draft validates against the `2025-12-11` schema, fetched from
  `static.modelcontextprotocol.io` that day, with no errors. Its description is 87 characters.
  Whether `2025-12-11` is still the newest schema was not re-read on this date.
- PyPI lists `0.112.0` (uploaded 2026-12-11), and its description carries the
  `<!-- mcp-name: io.github.MSKazemi/novafabric -->` marker.
- The GitHub Release `v0.112.0` is published (2026-12-11) with 4 assets.
- A clean Python 3.12 environment with `novafabric==0.112.0` installed from PyPI reports
  `serverInfo` `{"name": "novafabric-evidence", "version": "0.112.0"}` to an `initialize`
  request over stdio, and `tools/list` returns five tools, each with `readOnlyHint: true`:
  `list_capsules`, `get_capsule_summary`, `diff_capsules`, `get_capsule_lineage`,
  `verify_capsule`.

**Re-checked on 2026-12-10** against the registry repository's `main` branch
(`docs/reference/server-json/CHANGELOG.md`, `official-registry-requirements.md` and
`docs/modelcontextprotocol-io/package-types.mdx`):

- `2025-12-11` is still the newest released `server.json` schema. The registry's changelog lists
  one unreleased "Draft" change, template variables in remote transport URLs, which does not
  affect a stdio package.
- The draft still validates against the `2025-12-11` schema with no errors.
- Two publishing rules from the official requirements, both met by the draft:
  - each version must carry at least one package, remote endpoint or HTTPS `websiteUrl`
    (registry PR #1954, merged 2026-12-06). The draft has one PyPI package;
  - a record may be at most 128 KiB, and each string in `packages` at most 4,096 bytes (registry
    PR #1932, merged 2026-11-27). The draft file is 1,523 bytes.
- PyPI ownership is still checked through an `mcp-name: <server name>` string in the package
  description, followed by a newline, whitespace, an HTML tag or `-->`. The `README.md` marker is
  on its own line inside an HTML comment.
- PyPI's JSON API (checked 2026-12-11) names v0.111.0, uploaded 2026-12-11, as the newest
  `novafabric` release. Its description has the `mcp-name:` string; v0.110.0 and every earlier
  release do not.

**Which version can be listed: not v0.110.0.** The registry confirms that the publisher owns a
PyPI package by finding `mcp-name: <server name>` in that version's PyPI description, and
v0.110.0's description does not contain it. The marker is in `README.md` from 2026-12-07, and
v0.111.0 is the first release whose PyPI description has it.

## 1. A release a registry client can install and start

- [x] **The server is in a published release.** v0.110.0 is on PyPI and is the first release
  that contains `novafabric.mcp.evidence_server`; v0.109.0 does not.
- [x] **It can be started from the installed package alone.** In a clean environment with
  `novafabric==0.110.0` from PyPI, `nova mcp serve --scope DIR` answered `initialize` with
  `serverInfo` `{name: novafabric-evidence, version: 0.110.0}` and protocol `2025-06-18`. The
  draft launches it as `uvx novafabric mcp serve --scope DIR`, through the `novafabric` console
  script.
- [x] **The launch arguments in the metadata match `--help` of the release being listed.**
  - The draft lists `--scope` (required, repeatable, no default) and `--call-timeout` (default
    60). `nova mcp serve --help` of the `0.113.0` wheel shows these two and `--help`.
  - v0.110.0's `nova mcp serve --help` has `--scope` only; `--call-timeout` ships in v0.111.0.
- [x] **The status label is in the listing.** The server is **experimental**, and the draft's
  description starts with that word. A test requires it while the
  [server reference](mcp-evidence-server.md) carries that status.

## 2. Metadata claims, each checked against the code

Every claim in the listing's `title` and `description` (the registry caps both at 100
characters) must be true of the release being listed. The draft's description is "Experimental
read-only, offline MCP server: list, summarize, diff and verify NovaFabric Run Capsules".

- [x] **Tools.**
  - `tools/list` of the `0.113.0` wheel returns five tools, each annotated `readOnlyHint: true` and
    `openWorldHint: false`: `list_capsules`, `get_capsule_summary`, `diff_capsules`,
    `get_capsule_lineage` and `verify_capsule`. Tests pin the draft's description to those tools and
    the guides' tool lists to `TOOLS` in `src/novafabric/mcp/evidence_server.py`.
  - v0.110.0 serves three: `diff_capsules` and `get_capsule_lineage` first ship in v0.111.0, so the
    draft's word "diff" is true only from v0.111.0.
- [x] **Offline:** no network use, no subprocess, no writes. With the `0.113.0` wheel:
  - the [offline walkthrough](mcp-client-setup.md#offline-check-a-sealed-and-a-tampered-capsule) ran
    with networking disabled (`unshare -rn`) and exited 0;
  - the server ran under `strace -f` while all five tools were called over two capsules. The trace
    showed no internet socket, no `connect`, no `execve` beyond the server's own start, no file
    opened for writing or creation outside `/dev` and no `mkdir`, `rename` or `unlink`, and every
    capsule file was unchanged.
- [x] **No content:** no prompts, responses, tool arguments or tool results are returned. In the same
  run, marker strings in a captured command's argument and output, and in lines added to one
  capsule's `model-calls.jsonl` and `tool-calls.jsonl`, appeared in no result. This is a probe of
  those places, not a proof;
  `tests/mcp_evidence_server/test_conformance_gate.py` and
  `tests/mcp_inspector/test_inspector_smoke.py` check withholding in more detail.
- [x] Transport: stdio only. The draft lists no remote endpoint, and a test refuses one. The
  Streamable HTTP transport is not implemented. The SEP-1649 Server Card that `nova serve`
  publishes describes the HTTP surface, not this server.
- [x] **Verification wording.** The draft says only "verify NovaFabric Run Capsules". If a listing
  says more, say "verifies capsule seals offline", with the scope the tool itself states
  (`verification_level`). Do not say it proves who sealed a capsule: with a local key, the identity
  is self-asserted.
- [x] **Clients.** The draft names none. Name only clients with a **verified** row in
  [the client guide](mcp-client-setup.md#what-was-verified-and-with-what), with what was verified.

## 3. Name, namespace and ownership

- [x] **The server name is in a namespace the publisher can prove:**
  `io.github.MSKazemi/novafabric`.
  - With GitHub authentication, the registry grants `io.github.<login>/*` from the exact GitHub
    login, and compares the name against that prefix case-sensitively (registry source,
    `internal/api/handlers/v0/auth/github_at.go` and `internal/auth/jwt.go`, read on 2026-12-07).
  - So the case must be the login's: `MSKazemi`, the owner of the repository that
    `pyproject.toml` names. A test checks the name against that URL.
- [x] **PyPI ownership marker.** `README.md` ends with
  `<!-- mcp-name: io.github.MSKazemi/novafabric -->` on its own line. A test checks that the
  marker survives `scripts/pypi_readme_hook.py`, which rewrites the PyPI description at build
  time. Confirmed in the PyPI description of `0.112.0` on 2026-12-12. It is not in v0.110.0.
- [x] **`repository.url`** is `https://github.com/MSKazemi/novafabric`, the public repository.

## 4. Version parity

All of these must name the same version on the day of submission. Read on 2026-12-18:

- [x] the PyPI release: `0.113.0`. [The client guide](mcp-client-setup.md#claude-code) records an
  install from PyPI that day. PyPI itself was not queried again for this review, so its description
  and its `mcp-name:` marker were last read for `0.112.0`;
- [x] `version`, and the package `version`, in the registry metadata: `0.113.0`.
  `tests/docs/test_mcp_registry_draft.py` keeps both equal to `version` in `pyproject.toml`, and
  checks that `docs/release-process.md` bumps and commits `server.json` with it. The draft's version
  is a statement about the tree, not about PyPI: on the day of submission it must still equal the
  PyPI release being listed;
- [x] `serverInfo.version` in the server's `initialize` answer: `0.113.0` from the released wheel;
- [x] the GitHub Release and tag (`v0.113.0`, published 2026-12-17 UTC);
- [x] `README.md` ("Beta: v0.113.0." and the software citation), `llms.txt`, `CITATION.cff` and
  `publiccode.yml`: all `0.113.0`, and tests keep them equal to `pyproject.toml`;
- [x] the website: the <https://novafabric.ai> front page and getting-started page state
  `softwareVersion` `0.113.0`, and <https://novafabric.ai/llms.txt> says `v0.113.0`. The website is
  not built from this repository, so no test here covers it: read it again on submission day;
- [x] the install line. It is `uvx novafabric mcp serve --scope DIR` in
  [the client guide](mcp-client-setup.md), in the [server reference](mcp-evidence-server.md), in
  the CLI reference and on this page, and a test builds that line from the draft's package
  identifier, positional arguments and required `--scope` and compares it with each of the four
  pages that print it. The version floor those pages name, `novafabric>=0.110.0`, is the first
  release whose changelog has the server, and a test checks that it is not above the current
  version. `README.md` carries no install line for the server, only the ownership marker.

## 5. Evidence to keep with the submission

- [x] The output of the offline walkthrough, run from the released wheel (2026-12-18; capsule names
  are new on every run):

  ```text
  protocol 2025-11-25
  capsules 2
  01MA4NSRVX8A9RTNNX4Q159RTA valid = True []
  01MA4NSX6E7G0JADBGC1AED4TS valid = False ['evidence file modified after sealing: trace.jsonl']
  ```

- [x] The client verification table, re-run against the released version: the 2026-12-18 rows in
  [the client guide](mcp-client-setup.md#what-was-verified-and-with-what). Claude Desktop, Cursor and
  VS Code remain not verified.
- [x] The CI runs that tested the release commit (`ef5217616`), both successful:
  [CI](https://github.com/MSKazemi/novafabric/actions/runs/50183741947) and
  [MCP conformance](https://github.com/MSKazemi/novafabric/actions/runs/50183741948).
- [x] The draft validates against the schema it names. A test runs that check offline and also
  refuses a field the schema does not declare.

## 6. Before pressing submit

- [ ] Every unchecked item above is either checked or explicitly accepted by the owner.
- [ ] The submission is made by the owner, by hand, with the registry's own publishing tool. It is
  not wired into a release workflow.
