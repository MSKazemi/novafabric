# Read-only MCP evidence server (stdio)

**Status: experimental** (new in v0.110.0; tracked in
[issue #244](https://github.com/MSKazemi/novafabric/issues/244)). The tool names, arguments and
result fields may still change.

The evidence server lets an MCP client, such as an IDE assistant or an agent host, look at local
Run Capsules: list them, read a summary of one, and verify one's seal offline. It runs as a local
process that the client starts and talks to over stdin/stdout (the MCP stdio transport). It has no
network listener and needs no server deployment.

It is a different thing from the other MCP surfaces in NovaFabric:

| Surface | What it does |
|---|---|
| `nova mcp-proxy` | Records the traffic between an MCP client and *another* MCP server into a capsule. |
| `nova mcp scan` | Scans an MCP server manifest for supply-chain risks. |
| SEP-1649 Server Card (`/.well-known/mcp.json` on `nova serve`) | Describes the `nova serve` HTTP surface. It does **not** advertise this stdio server. |
| **This server** | Answers read-only questions about capsules already on disk. |

## Start it

`nova mcp serve` starts the server (works today, new in v0.110.0; v0.109.0 and earlier releases do not
have it). From an install of v0.110.0 or later, or a checkout of `main`:

```bash
uv run nova mcp serve --scope ~/.novafabric/capsules
```

From v0.110.0 on, an MCP client can launch it straight from PyPI with
[`uvx`](https://docs.astral.sh/uv/guides/tools/), without a separate install step (`novafabric` is
the package's console script, an alias of `nova`):

```bash
uvx novafabric mcp serve --scope /abs/path/to/capsules
```

`nova mcp serve` is a thin launcher: it hands its arguments unchanged to the same server, which
validates them, and it imports the server only when it runs, so `nova --help` does not load it.
The module form keeps working and behaves the same:

```bash
python -m novafabric.mcp.evidence_server --scope ~/.novafabric/capsules
```

`--scope` is required, and it has no default. Each `--scope` directory is one whose **direct
child directories** are capsules (`~/.novafabric/capsules` is where `nova capture` writes by
default). Repeat `--scope` to allow more than one directory, up to 16. Each is resolved once to its
real path when the server starts. The filesystem root is refused.

`--call-timeout SECONDS` (new in v0.111.0, not in v0.110.0) sets the wall-clock limit of one tool call: 60 seconds by default, more
than 0 and at most 3600. A call still running at the limit is answered with a `timeout` tool error
and its result is discarded, so a slow disk or a very large capsule never produces a late or
partial answer. Python cannot stop the running call, so it carries on until its read returns.
Until it does, every new tool call gets `busy`, and if it never returns only a restart clears
that; `ping` and `tools/list` still answer. Python does not wait for the call at exit, but a read
stuck in the kernel, such as on a hung network mount, can still delay exit until it returns.

The process prints protocol messages on stdout and nothing else (no banner, no progress output).
Warnings and errors go to stderr. It exits 0 when the client closes stdin, and 2 when `--scope` is
missing or is not a usable directory, `--call-timeout` is not a usable limit, or an argument is
not recognized.

### Client configuration

Most MCP clients take a command and its arguments. In the common `mcpServers` JSON shape:

```json
{
  "mcpServers": {
    "novafabric-evidence": {
      "command": "/abs/path/to/venv/bin/nova",
      "args": ["mcp", "serve", "--scope", "/abs/path/to/capsules"]
    }
  }
}
```

Use the absolute path of the `nova` executable in the environment where NovaFabric is installed
(v0.110.0 or later), and of the scope directory: clients usually start the server without your shell's
`PATH`, and a config file does not expand `~`. With v0.110.0 or later on PyPI, the
entry can also be `"command": "uvx"` with `"args": ["novafabric", "mcp", "serve", "--scope",
"/abs/path/to/capsules"]` instead. `"command": "/abs/path/to/venv/bin/python"` with
`"args": ["-m", "novafabric.mcp.evidence_server", "--scope", "/abs/path/to/capsules"]` also
works. The test suite
drives the server with the official MCP Python SDK client. Per-client setup (Claude Code, Claude
Desktop, Cursor, VS Code), what was verified with each, and troubleshooting are in
[MCP client setup](mcp-client-setup.md).

## What a result vouches for

*The behaviour in this section is in v0.124.0 and later; v0.122.0 and earlier releases do not have it.*

No tool presents evidence as better than it is:

- `get_capsule_summary`, `diff_capsules` (each side), `get_capsule_lineage` and `verify_capsule`
  return `capture_incomplete` and `capture_tampered`. They are `true` when the manifest records
  that the capture stopped part way, or that the workload tampered with the capsule while it was
  recorded. Both notes live in `metadata`, which is withheld, so without the flags a capture
  killed half way reads as `status: success`. Only the booleans are returned: the recorded notes
  are not, neither as a field nor in `verify_capsule`'s `errors`. `replay_support`
  returns them too whenever `capsule.yaml` can be read, even if another file it needs cannot.
- **Experimental.** `get_capsule_summary` and each side of `diff_capsules` return `capture_gaps`
  when the manifest says something was not captured: `wire_capture` (`unavailable`,
  `not-reported`, `none-active`, `skipped-concurrent`, `scoped-truncated`, or `unrecognised` for
  any other value), `in_pod_capsule_sync` (`failed` or `damaged`), `workload_output: incomplete` and
  `capture_health: not-written` (records were lost and `capture-health.json` could not be written). With a
  `wire_capture` or `capture_health` gap, a `model_call_count` or `tool_call_count` of 0 does not mean that no call
  was made. The field is absent otherwise, and its absence does not show that capture was
  complete. The recorded reasons are not returned.
- The same four tools and `replay_support` return `torn_streams`, the names of the capsule's
  `.jsonl` streams that end in a partial record: a write was cut short and that record is lost.
  The field is absent otherwise. It does not change `valid`.
- The same four tools return `tampered: true` for a capsule whose seal was removed: a `.seal/`
  renamed to a kept-seal directory that no unseal record explains, or one deleted while this host's
  NovaSeal log holds the run's seal. The field is absent otherwise. It is the verdict the exports
  act on, so such a capsule reads as tampered, not merely `sealed: false`, and `verify_capsule`
  gives the reason in `errors`. A removal recorded by `nova redact --force-unseal` is not
  flagged. The same flag marks a `.seal` that holds no signed manifest (emptied, or replaced by a
  link or a file). A deleted seal can be told from one never made only where the log is
  ([a removed seal](../architecture/sealing-and-verification.md#a-removed-seal)).
  `list_capsules` does not check this: its `sealed` says only whether a seal is present.
- A sealed manifest whose DSSE signature does not verify is refused by the three read tools
  (`capsule_unreadable`). `signature_checked` stays `false`: no seal verification is reported
  by them.
- `get_capsule_lineage` returns `seal_check`, which compares the `lineage.jsonl` bytes it read
  with the signed manifest, and returns no edges unless the value is `unsealed`, `match` or
  `no_digests`:

  | `seal_check` | Meaning | Edges |
  |---|---|---|
  | `unsealed` | the capsule has no seal | returned |
  | `match` | the bytes are the ones the signed manifest records, or there was and is no file | returned |
  | `no_digests` | the seal predates per-file digests and covers no lineage file | returned |
  | `modified` | the file differs from what was sealed | none |
  | `missing` | the seal records the file, and it is gone or unusable | none |
  | `not_covered` | the file was added after sealing | none |
  | `seal_invalid` | there is a `.seal` without a signed manifest (run links are withheld too) | none |
  | `seal_removed` | no seal, and no record explains its absence: tampering or damage (run links are withheld too) | none |

  `match` covers this one file and a self-asserted signer. The rest of the capsule is checked
  by `verify_capsule` only.

## Tools

**Two tools and one option are new in v0.111.0.** v0.110.0 has three tools: `list_capsules`, `get_capsule_summary` and `verify_capsule`. `diff_capsules`, `get_capsule_lineage` and `--call-timeout` first ship in v0.111.0.

`verify_bundle` and `replay_support` are new in v0.124.0. The server now has seven tools.

All seven tools are declared `readOnlyHint: true`, `destructiveHint: false`,
`idempotentHint: true`, `openWorldHint: false`, and accept no arguments other than the ones listed.

| Tool | Arguments | Returns |
|---|---|---|
| `list_capsules` | `root` (scope index, optional), `cursor` (optional), `limit` (1–200, default 50) | `capsules`: `{root, capsule, sealed}` per capsule, `count`, `next_cursor` (`null` on the last page) and `skipped_unaddressable`, the number of capsule directories skipped because their name could not be passed back as a `capsule` argument (not valid UTF-8, a control or invisible character, or a name the secret-redaction rules would mask, such as a 64-character hex digest; the other tools still accept that name). `skipped_unreadable` counts the directories whose contents could not be examined (permissions, an I/O error), so whether they are capsules is unknown; it is in v0.124.0 and later. `sealed` means a seal is present, not that it verifies. |
| `get_capsule_summary` | `capsule`, `root` (optional) | Allowlisted manifest fields (`fields`) whose value has [the field's form](#the-form-a-summary-value-must-have), the names of the fields it withheld (`withheld_fields`), the evidence file names the seal covers (`evidence_files`), `manifest_source`, `sealed`, [`sealed_manifest_digest`](#the-digest-to-quote) and its status, `capture_incomplete`, `capture_tampered` and, for a removed seal, `tampered`. `signature_checked` is always `false`. |
| `diff_capsules` | `capsule_a`, `capsule_b`, `root_a` and `root_b` (both optional) | What the two manifests claim, compared. `fields` holds `same` (field names), `different` (both values and `display_identical`), `only_a`, `only_b` and `not_compared` (field names), for the same allowlist the summary uses. `evidence_files` holds `only_a`, `only_b` and `digest_differs` (each `{names, count, truncated}`), `same_count`, and `recorded`: `present`, `absent` or `unusable` for each side. Also `a` and `b` (`root`, `capsule`, `manifest_source`, `sealed`, `capture_incomplete`, `capture_tampered` and, for a removed seal, `tampered`), `basis`, and `signature_checked`, always `false`. |
| `get_capsule_lineage` | `capsule`, `root` (optional), `cursor` (optional), `limit` (1–200, default 50) | One page of the edges in the capsule's own `lineage.jsonl` (`edges`, and `count`, the number on this page), with only structural fields: `edge_id`, `edge_type`, `direction`, `created_at`, `confidence`, `schema_version`, `capsule_run_id`, `emitter` (`name`, `version`), `source` and `target` (`kind`, `run_id`, `asset_ref`) and `evidence_refs`. Also `withheld_edge_fields` (`{names, count, truncated}`), `skipped_lines`, `next_cursor`, `run_links` (`parent_run_id`, `replay_of_run_id`, `replay_mode`, `session_id` from the manifest), `withheld_run_links`, `lineage_file` (`present`, `absent` or `unusable`), `basis`, `manifest_source`, `sealed`, `seal_check`, `capture_incomplete`, `capture_tampered`, `tampered` for a removed seal, and `signature_checked`, always `false`. |
| `verify_capsule` | `capsule`, `root` (optional) | `valid`, `sealed`, [`sealed_manifest_digest`](#the-digest-to-quote) and its status, `signature_ok`, `capsule_binding_ok`, `capsule_id_ok`, `timestamp_ok`, `timestamp_trust`, `log_inclusion`, `identity_trust`, `unanchored_claims`, `errors`, `verification_level`, which says what was checked, `not_covered_by_seal`, `completeness`, `capture_incomplete`, `capture_tampered` and, for a removed seal, `tampered`. |
| `verify_bundle` | `bundle`, `root` (optional) | `valid`, `signer_trust` (`anchored`, `untrusted`, `unanchored` or `none`), `signer_fingerprints`, `run_ids` (runs a verified statement signs), `signature_ok`, `manifest_hash_ok`, `artifacts_ok`, `complete` (no listed artifact is missing), `no_extras`, `subjects_ok`, `attestations_verified`, `members_signed`, `unsigned_members` (`{names, count, truncated}`), `seal_notes`, `scope_note` (set when the bundle says it is a selection; `null` does not mean it holds every run), `timestamp_ok`, `errors`, `errors_truncated`, `verification_level`, and `completeness`, always `not_checked`. |
| `replay_support` | `capsule`, `root` (optional) | **Experimental.** `modes`: for each of `forensic`, `semantic`, `exact`, `mocked` and `intervention`, a `status` (`blocked`, `unknown` or `no_known_blocker`), `blockers` (a `code`, and where it applies `count`, `guard`, `file` or `lifted_by`), `notes` and `reexecutes_workload`. Also `seal` (`state`, `reason`), `executed`, always `false`, `basis`, and `tampered` for a removed seal. |

`capsule` is the capsule's directory name exactly as `list_capsules` returns it. `root` is the
index of a `--scope` directory in the order you gave them. You need `root` only when two scope
directories hold a capsule of the same name.

`bundle` is the file name of an Evidence Bundle (`nova export-evidence`) that sits directly in a
scope directory: one path segment ending in `.zip`, never a link. The check is the one
`nova verify <bundle>.zip` runs, offline. If an operator trust list is configured
(`NOVAFABRIC_EVIDENCE_TRUSTED_KEYS`, or `evidence-trusted-keys.pem` under `NOVAFABRIC_HOME`), the
server reads it, although it is outside the scope, and a bundle signed by another key is not valid.
Without one, `valid: true` shows that the bundle is consistent, not who made it. No TSA trust chain
is checked. Files over 1 GiB are refused.

`replay_support` answers "what would `nova replay` refuse up front?" for each mode, with default
flags. It runs no command and writes no replay result. It calls the checks the replay engine
calls, on `capsule.yaml`, `replay.yaml`, `env.lock` and the two call streams (16 MiB and 50,000
records at most, with 1 MiB for `replay.yaml` and `env.lock` and 512 KiB for `capsule.yaml`; past
that every mode is `unknown`), and returns codes and counts, never the engine's messages, which quote the command line and tool names. `no_known_blocker` does not mean a
replay would succeed or match: the policy gate, `--environment`, `--hermetic`,
`--refuse-undeclared`, the program and its dependencies are not checked. For an adapter capsule
whose entry file would have to be compared with its recorded digest, `mocked` and `exact` are
`unknown`, because the server reads no file a capsule names. **Tool-call schema drift is not
checked**: a schema inside a capsule can hold a regular expression that runs for hours, past any
call timeout, so the server evaluates none. When a tool call declares `arguments_schema_ref` or
`result_schema_ref`, `exact` carries the note `schema_drift_not_checked` and is `unknown` unless
something else blocks it; `nova replay --mode exact` does the check. A line of a call stream that is not
valid JSON is left out, as `nova replay` leaves it out: the answer then counts such lines per file
in `skipped_lines`, and every mode carries the note `call_lines_not_read`, because a blocker that
the lost call would have caused cannot be seen. `exact` also carries it as a blocker, because
`nova replay --mode exact` finds such a capsule not eligible. It also finds a capsule whose
manifest says calls may not have been captured not eligible (blocker `calls_not_captured`), and one
whose `capture-health.json` counts a model or tool call as not recorded, or cannot be read.
`semantic` carries the note
`no_score_fewer_than_two_responses`, or `no_score_no_response_text` when no recorded response has
text (tool-call-only turns), when a replay could give no similarity score. Its seal check is `nova replay`'s own,
so it reads this host's NovaSeal configuration and log. When a file it needs cannot be read,
`modes` holds only `status` and `blockers`.

A `capsule.yaml` over 512 KiB (the manifest of some thousands of captured files) is not parsed at
all by `replay_support`, so its seal is not checked either: `seal.state` is `not_checked`, a
removed seal is not looked for, and `capture_incomplete` and `capture_tampered` are left out. Use
`verify_capsule` for the seal. The other tools read a manifest of up to 16 MiB.

`replay_support` also answers `unknown` (`input_too_large`) when replay would have to compare
more than 1,000,000 record pairs: proxy records with the in-process records of the same tool and
arguments, or, in a capsule made before role markers, wire records with later records of the same
request. A `command` in `capsule.yaml` that is not a list of arguments (or one string) is the
blocker `no_reexecutable_command`.

A sealed capsule's summary is read from the signed payload in `.seal/manifest.dsse`, not from
`capsule.yaml`, so an edited `capsule.yaml` cannot change it, and it is returned only when the
envelope's signature verifies. That is not a seal verification: only `verify_capsule` returning
`"valid": true` means the seal checked out.

`diff_capsules` reads each side the same way and compares only what the manifests say. It opens
no evidence file, and it returns no digest value: a changed digest is reported by file name. Fields
outside the summary allowlist are not compared. A difference, or a match, is between two claims;
run `verify_capsule` on each side before relying on it.

- Values are compared whole and by type, so `.inf` and the string `"inf"` differ, and so do a
  YAML timestamp and the same text as a string. Mapping order does not matter.
- A value is shown cut, masked and bounded like a summary field. When two different values look
  the same once shown, `display_identical` is `true`.
- A field too large or too deeply nested to compare within the summary's size budget (a YAML
  alias bomb, a self-referencing alias) is listed in `not_compared`, never guessed.
- Evidence files are compared by each entry's `sha256`, as `nova verify` does. `recorded` is
  `absent` when a side lists no `evidence_digests`, and `unusable` when the map is not a mapping
  of names to `{sha256, …}` entries or has more than 10,000 entries. Unless both sides are
  `present`, no file is reported as added, removed or changed.
- A refusal names the side it came from (`capsule_a: …` or `capsule_b: …`).

- A value the summary would withhold as not in its field's form is shown as
  `"[value withheld: not in the field's form]"`. The comparison is still made on the whole value.

A content-level comparison of two runs is `nova diff`, run by the operator.

`get_capsule_lineage` reads only the capsule's own `lineage.jsonl`, with the same no-link rules,
up to 16 MiB; a link, a special file or a larger file is `unusable` and is not read. It never reads
the registry lineage store (`nova lineage`), which lives outside the scope, so cross-run lineage
recorded only there is not shown.

- An edge's `facets`, `attributes`, an endpoint's `registry` and `artifact_ref`, and any field not
  listed above are withheld, and their names are returned in `withheld_edge_fields`, for the
  edges on this page. A field name that is not a plain identifier is shown as `<unnamed field>`.
- A listed field is returned only when its value has the form that field allows, exactly as
  recorded; otherwise it is left out and named in `withheld_edge_fields` (or `withheld_run_links`).
  `edge_type`, `direction`, `confidence` and endpoint `kind` must be values of
  `schemas/lineage-edge.schema.json` (`edge_type` includes the legacy values capture still
  writes, such as `consumed` and `produced_by`). Ids, versions and run links must be id-shaped:
  letters, digits and `. _ + -`, at most 128 characters, so no path, URL, e-mail address, host
  with a port or sentence with spaces fits. An asset reference may also hold `:`, for typed and pinned references such as
  `model:foo@1.0.0+sha256:…`, and `@`, so in that field a value shaped like `host:port` or like an
  e-mail address is not withheld. `created_at` must be an ISO 8601 timestamp, and each `evidence_refs`
  entry a capsule-relative file name.
- An id-shaped value is returned as recorded: the tool cannot tell an id from, for example, a host
  name that has the same shape. Secrets in returned values are masked, as in every other result.
- A line that is not a JSON object with `source` and `target` objects is counted in
  `skipped_lines` (for the lines this page read) and never returned. Lines end at `\n` only.
- Each page parses only its own lines and reads at most 10,000 non-blank lines, so a page can hold
  fewer than `limit` edges and still have a `next_cursor`, an offset into the file. A UTF-8 byte
  order mark at the start of the file is ignored, and a run link set to null counts as absent.
- Only this file is compared with the seal (`seal_check`, above): run `verify_capsule` before
  relying on it.

### What `verify_capsule` checks

It runs the same verification as `nova verify` on a machine with no `novaseal.yaml`. That covers
the DSSE signature, the binding of the seal to this directory and its evidence digests, and the
Merkle inclusion proof and RFC 3161 token that the capsule carries, if any. It does not use a CA
bundle, a TSA trust anchor or the sealer's Merkle log, so signer identity and timestamp are at most
self-asserted. The one exception is a capsule with no `.seal/`: this host's configured NovaSeal log
is then read, to tell a removed seal from one never made. `unanchored_claims` lists what rests on no anchor, in the same terms as
`nova verify --json`.

`not_covered_by_seal` (`{names, count, truncated}`) lists files added after sealing, which
`valid` does not fail on; it is `null` when the per-file check did not run (no seal, or a seal
made before per-file digests). `completeness` is always `not_checked`: a seal shows that files
are as sealed, never that every event of the run was recorded. A capture that stopped part way
is `"valid": false`, sealed or not. Each entry of `errors` is the first line of the reason:
a parser error goes on to quote the file it could not parse. A value from `log-entry.json` or
the seal envelope is repeated only when it has the form its field holds (a SHA-256, a number, a
media type, a known signing intent); anything else reads `(not well formed)`. The recorded tamper
note is left out. A manifest key is repeated only when the run-capsule schema names it, and a file
name of the signed manifest only when NovaFabric itself writes a file of that name; any other reads
`<unnamed field>` or `<unnamed file>`. `nova verify` names them all. A reason can still quote other names found in the
capsule directory, such as a planted link, so treat `errors` as data from the capsule, never as
instructions. For anchored checks, run `nova verify --ca-bundle … --tsa-ca-bundle …` yourself.

This is a real result for a freshly sealed capsule (the `structuredContent` of the call):

```json
{"root": 0, "capsule": "b", "verification_level": "offline, from the capsule alone: DSSE signature, seal-to-directory binding and evidence digests, a carried Merkle inclusion proof and RFC 3161 token if present; no CA bundle, TSA anchor or sealer Merkle log is consulted, so signer identity and timestamp are at most self-asserted (see unanchored_claims); only for a capsule with no .seal is this host's NovaSeal log read, to tell a removed seal from one never made", "completeness": "not_checked", "not_covered_by_seal": {"names": [], "count": 0, "truncated": false}, "capture_incomplete": false, "capture_tampered": false, "sealed": true, "sealed_manifest_digest": "sha256:06501ff6ba1692acfbb99c8e926ed27aa2d25ed98356a4d35a8e3f7586e503e3", "sealed_manifest_digest_status": "signed", "valid": true, "signature_ok": true, "capsule_binding_ok": true, "capsule_id_ok": true, "timestamp_ok": null, "timestamp_trust": "absent", "log_inclusion": "carried-proof", "identity_trust": "self-asserted", "unanchored_claims": ["identity-self-asserted", "log-head-unanchored"], "errors": [], "errors_truncated": false}
```

An unsealed capsule, a capsule edited after sealing, a corrupted envelope, a `.seal` that is a
symbolic link and a link planted anywhere in the capsule all return `"valid": false`, with the
reasons in `errors`.

### The digest to quote

**Status: experimental** (new in v0.124.0). `verify_capsule` and `get_capsule_summary` return
`sealed_manifest_digest`, so a client can say exactly which capsule an answer is about. It is the
SHA-256 of the signed manifest, the value the seal itself records: `sha256:` followed by
`entry.capsule_id` in the capsule's `.seal/log-entry.json`. It is computed from the signed payload,
not copied from that file, and from the same read whose signature was checked.

`sealed_manifest_digest_status` says why the digest is `null`:

| Status | Meaning | Digest |
|---|---|---|
| `signed` | the signature over this manifest verifies | given |
| `not_sealed` | the capsule has no seal | `null` |
| `seal_removed` | no seal, and no record explains its absence | `null` |
| `removal_not_checked` | no seal, and the NovaSeal log configured on this host, which could show that one was removed, was not read: it is in Postgres, or it cannot be opened or read, or the `novaseal.yaml` that names it cannot be used or may misspell `merkle_db`, or one of its entries cannot be, or `capsule.yaml` names no run to look for | `null` |
| `seal_invalid` | there is a `.seal`, but no signed manifest whose signature verifies | `null` |
| `changed_during_check` | the seal was replaced while it was being checked; `valid` is `false`, so check again | `null` |

[`nova verify --json`](../cli-reference.md#nova-verify-capsule) and the dashboard's
`POST /api/runs/{run_id}/verify` give the same two fields for a capsule directory, so an answer from
this server can be matched with theirs.

- **Quote it together with `valid`.** The digest names what was signed. With `"valid": false` the files
  in the directory may be different ones. The summary checks no evidence file at all.
- **`removal_not_checked` is not a finding.** It says only what was not checked. `not_sealed` can also
  hide a removed seal: where there is no log file, or the log does not name the run, nothing shows it.
- It says nothing about who signed, and a capsule changed after the answer still has the old digest in
  that answer.
- It is **not** the `capsule_digest` of an [MLflow link](mlflow.md) or a proof card, which covers the
  capsule's files. Do not compare the two.

## Access scope and what is never returned

- **Only direct children of a scope directory.** A `capsule` value must be a single path segment:
  no `/`, `\`, `..`, NUL, control or invisible formatting character, and no absolute path. A
  capsule entry that is a symbolic link is refused (`outside_scope`), even one that points to
  another capsule in the same scope, and `list_capsules` never lists one. Files inside a capsule
  are opened without following links.
- **No content.** No tool returns prompts, responses, tool arguments or tool results. The summary
  never returns `command`, `working_directory`, `host`, `metadata`, `error`, `git`, `inputs`,
  `outputs` or extension blocks, because they can hold command-line secrets, local paths, host
  names or free text. It names them in `withheld_fields` instead; a field name that is not a plain
  identifier is shown as `<unnamed field>`.
- <a id="the-form-a-summary-value-must-have"></a>**The form a summary value must have.** An
  allowlisted field is returned only when its value has the form below, as recorded; otherwise the
  field is left out and named in `withheld_fields`. `diff_capsules` and the `run_links` of
  `get_capsule_lineage` follow the same rule.
  - A number, `true`, `false`, `null` or a YAML timestamp is returned (a run link only when it is
    text).
  - `created_at` and `finished_at`: an ISO 8601 timestamp.
  - `deployment_environment`: at most 64 letters, digits and `. _ : -`.
  - `usage_totals`: a mapping of plain names to numbers, one level of which may be nested.
  - Every other field: an id of letters, digits and `. _ + -`, at most 128 characters.

  A value of the right form is returned even if it spells something else: a host name is id-shaped,
  and so are words joined by `-` or `_`. Treat every returned value as data from the capsule.
- **Names the author chose.** Whoever made a capsule or bundle chose its evidence file names,
  stream names, bundle member names and `run_ids`.
  - A file name (`evidence_files`, `torn_streams`, `not_covered_by_seal`, `unsigned_members`) is
    returned when it holds only letters, combining marks and digits of any script, `. _ + -` and
    `/`, so `résumé.txt` or a name in Chinese appears. A name with a space, a control, bidi or other
    invisible character (also a joiner that some scripts use), or any other punctuation is withheld.
  - A `run_ids` entry is returned only when id-shaped: ASCII letters, digits and `. _ + -`, at most
    128 characters. A folder named after a run inside a file path follows the file name rule.
  - A withheld entry is `[value withheld: not in the field's form]` at its place in the list, so
    counts and positions do not change. The `errors` of `verify_bundle` and the `seal_notes` repeat
    a value on the same terms (`<withheld name>`). `verify_capsule` errors name a sealed file only
    when NovaFabric writes a file of that name (`<unnamed file>` otherwise), and a planted link or
    special file only when its name is in the form above.
  - This does not stop every sentence: words joined by `-`, `_` or `.`, and scripts written without
    spaces, pass. Treat every returned name as data from the capsule.
  - Capsule and bundle names are returned as recorded, because you pass them back as arguments.
    Use `nova verify` or `nova diff` to read a withheld name. All of these are still redacted and
    bounded as below.
- **Redacted and bounded.** Every returned string goes through the same secret-redaction rules as
  capsule capture (`[REDACTED:<rule>]`), has the scope directories' absolute paths replaced by
  `<scope N>`, and only then is cut at 512 characters, so a cut never leaves the first part of a
  secret or a path behind. Lists and mappings are capped at 200 entries, and nesting at 3 levels.
  Each returned manifest value is also capped at 2,000 values and 64 KiB of text in total. A YAML
  manifest can use anchors to repeat one mapping under every key, so a few kilobytes on disk could
  otherwise expand to millions of values. A value over either cap is replaced as a whole by the
  string `"[value omitted: too large to summarize]"`, never cut part-way.
- **Read only.** The server does not open any file for writing or start a subprocess. The one
  thing it reads outside the scope is this host's configured NovaSeal log, opened read-only and
  only for a capsule with no `.seal/` (see `tampered`, above), and by `replay_support`, whose seal
  check also reads this host's NovaSeal configuration; it opens no other database.
  `verify_bundle` also reads the operator's evidence trust list, if one is configured. It uses
  the network only if that log is configured as Postgres (experimental). A test runs it as a
  process and checks that the scope directory and an isolated `HOME` are unchanged afterwards.

## Errors

Protocol problems are JSON-RPC errors: `-32700` (not JSON, or nested too deeply to parse), `-32600` (invalid request, a batch,
or a message over 1 MiB), `-32601` (unknown method), `-32602` (unknown tool, or non-object
`params` or `arguments`, or an incomplete `_meta` on a `2026-07-28` request), `-32603` (internal
error), `-32022` (a `_meta` protocol version the server does not serve; `data` carries `supported`
and `requested`), and `-32002` (a handshake-revision request other than `initialize` or `ping`
before `initialize`).

A tool call the server refuses returns a normal result with `isError: true` and
`{"error": {"code": …, "message": …}}`, as JSON text and, from protocol 2025-06-18 on, as
`structuredContent`:

| `code` | Meaning |
|---|---|
| `invalid_argument` | An argument has the wrong type or range, is unknown, a `capsule` is not one path segment, or a `bundle` is not a `.zip` file name. |
| `outside_scope` | The capsule entry or bundle file is a symbolic link or resolves outside its scope directory. |
| `capsule_not_found` | No capsule directory of that name in scope. |
| `ambiguous_capsule` | More than one scope directory holds that name. Pass `root`. |
| `capsule_unreadable` | The signed manifest's signature does not verify, or the manifest is present but unusable: a link, a special file such as a FIFO, over 16 MiB, not valid UTF-8, JSON or YAML, nested too deeply to parse, or not a mapping. Also a seal or manifest this server has no permission to read; the message says so, and `verify_capsule` answers `valid: false` for such a seal. Also a capsule that cannot be examined (permissions, I/O error), so that it is not reported as absent. Without `root`, also when one scope holds a readable capsule of that name and another cannot be examined; pass `root`. |
| `bundle_not_found` | No file of that bundle name in scope. |
| `ambiguous_bundle` | More than one scope directory holds that bundle name. Pass `root`. |
| `bundle_unreadable` | The bundle is not a regular file, not a usable ZIP bundle or too large, or the configured trust list cannot be used, or the file cannot be examined (permissions, I/O error). Without `root`, also when another scope holds a readable bundle of that name; pass `root`. |
| `scope_unreadable` | `list_capsules` could not read a scope directory: it was removed, or permissions or an I/O error stop it. In v0.124.0 and later. |
| `response_too_large` | The result would exceed 512 KiB. Ask for a smaller page. |
| `internal_error` | The tool failed. The exception type is in the result. Its type and code location are on the server's stderr. |
| `timeout` | The call did not finish within `--call-timeout` seconds. Its result is discarded, never sent late. The tool name and the limit are on the server's stderr. |
| `busy` | An earlier call that hit the time limit is still running. Retry later, or restart the server if it never finishes. |

MCP hosts often keep a server's stderr in their own logs, so the server never logs an exception's
message, which could quote capsule content, a secret or a path. It logs the exception type, the
tool, and the innermost frames as `file.py:line:function`, using base names only.

## Protocol versions

The server speaks both kinds of MCP revision, and one process serves either or both.

| Revision | How a client starts | Methods |
|---|---|---|
| `2026-07-28` (new in v0.111.0, not in v0.110.0) | No handshake. Each request carries `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities` in `params._meta`. | `server/discover`, `tools/list`, `tools/call` |
| `2025-11-25`, `2025-06-18`, `2025-03-26` | `initialize` | `initialize`, `ping`, `tools/list`, `tools/call` |

For `2026-07-28`:

- `server/discover` lists `2026-07-28` as the supported version. It lists only versions that can be
  put in `_meta`; the older revisions are reached through `initialize`.
- A request carrying only one of the two `_meta` fields is `-32602`. Another version in `_meta` is
  `-32022`.
- Every result carries `resultType: "complete"` and names the server in
  `_meta["io.modelcontextprotocol/serverInfo"]`. `server/discover` and `tools/list` also carry
  `ttlMs: 0` and `cacheScope: "private"`.
- `ping` no longer exists in this revision. `subscriptions/listen` is not offered, because the tool
  list never changes while the server runs. Both are `-32601`.

For the older revisions, if `initialize` asks for a revision not listed above, the server answers
with `2025-11-25`, and the client decides whether to continue.

The server handles one request at a time, in the order received. In every revision it honours
`notifications/cancelled` (new in v0.111.0; v0.110.0 ignores it):

- A request cancelled while it waits its turn is never run.
- A request cancelled while it runs is never answered. The tool itself is not interrupted,
  because Python cannot stop a thread: it runs to its end or its time limit, and the requests
  behind it wait for that, as before.
- Nothing else is sent for a cancelled request, not even a `timeout`. `initialize` cannot be
  cancelled. A cancellation that names no pending request, or is malformed, is ignored, and the
  string `"1"` does not name the request with the integer id `1`.

To see a cancellation behind a running call, the server reads up to 32 requests ahead. With more
than that waiting, it stops reading until there is room, so a cancellation further down the pipe
takes effect only then.

There are no resources, prompts, sampling or subscriptions in any revision. JSON-RPC batches are
refused. Responses are written as ASCII-only JSON, so a non-ASCII or lone-surrogate
value in a request or a file name is escaped, never a reason for the process to stop. A request
the server cannot handle is answered with an error, and the next line is still read.

## Conformance gate

`tests/mcp_evidence_server/test_conformance_gate.py` pins the contract above (issue
[#245](https://github.com/MSKazemi/novafabric/issues/245)). It runs in the ordinary `unit` CI job
on fixtures built at test time, with no network, LLM or API key. It checks:

- **Protocol.** Every response is one ASCII JSON-RPC 2.0 line that echoes the request id and holds
  exactly one of `result` or `error`. It pins the error-code table above. For a request without the
  `2026-07-28` `_meta` fields, only `initialize` and `ping` are answered before `initialize`. Every unadvertised method family (resources, prompts,
  logging, completion, sampling, elicitation, tasks, roots) is `-32601`. A request for a tool that
  does not exist, such as a replay, diff, export or delete tool, is `-32602` and is never
  approximated by another tool. The initialize capabilities and the `tools/list` schemas are exactly
  what the server implements: every declared argument is accepted, and an undeclared or missing
  required one is refused. The `nova serve` Server Card does not advertise this server.
- **Privacy.** At every supported protocol revision, across every tool and every refusal, no
  result contains prompt or response content, recorded tool arguments, a command-line secret, the
  host name, a value from the server's environment, the content of a file outside the scope, or an
  absolute path. An unexpected failure leaks none of these into the result or the log.
- **Adversarial capsule data.** It covers traversal and invisible-character names, a capsule entry,
  manifest or seal envelope that is a link out of scope, and FIFOs planted as a manifest, an evidence
  file or the envelope, which are refused without blocking. It also covers malformed, non-UTF-8,
  over-size and too-deeply-nested manifests, a YAML anchor bomb, and secrets and scope paths placed
  across the 512-character cut. Each gets the documented refusal or a bounded answer.
- **Seal failure modes.** No seal, an empty `.seal/`, a bad signature, a truncated envelope, a
  missing evidence file (partial provenance) and an edited evidence file each return
  `"valid": false` with reasons. A 4 MiB trace verifies without any of it entering the result.
- **Offline.** A whole session, including verification of a sealed capsule, runs with socket
  connects, name lookups and subprocess starts disabled, and tries none of them.

`tests/mcp_evidence_server/test_call_timeout.py` covers the per-call limit. A verifier held up the
way a slow disk would hold it up gets `timeout` at the limit, with no `valid` field. Later tool
calls get `busy` and never run beside it, while `ping` answers. The late result is never sent, and
the stdio loop still ends at end of input. The slow read is simulated with an event the test
controls rather than a real slow device, so the test does not depend on machine speed.

`tests/mcp_evidence_server/test_modern_protocol.py` covers the `2026-07-28` rules above, and
`tests/mcp_evidence_server/test_cancellation.py` covers cancellation and the read-ahead limit.

`tests/mcp_evidence_server/test_stdio_transport.py` drives the real process, with and without a
handshake, and with the official MCP Python SDK client when it is installed.

The `golden-capsule` CI job runs every test in `tests/mcp_evidence_server/` a second time, against
the built wheel installed in a clean virtual environment, with the official client (`mcp`, the
version in `uv.lock`) installed. There, the server, the `nova mcp serve` command and the module
the client starts all come from the installed package, not the source tree, and a skipped or
expected-failure test fails the job.

The `uv.lock` client is SDK 1.x, which uses the handshake. The same job also installs SDK 2.x into
a separate environment, locked by hash in `.github/tools/mcp-client`, and runs
`test_modern_client.py`: in `auto` mode that client must negotiate `2026-07-28`, and in `legacy`
mode `2025-11-25`.

The `inspector-smoke` job in `mcp-conformance.yml` drives the server with a third client, the
official [MCP Inspector](https://github.com/modelcontextprotocol/inspector) CLI. Its version is
pinned and locked in `.github/tools/mcp-inspector`. The job runs `tests/mcp_inspector/` inside a
network namespace with no route out, with an empty environment and no API key. A skipped test fails
the job. Through the Inspector, on fixed fixtures (an unsealed, a sealed and a tampered capsule), it
checks the following:

- `tools/list` returns the server's tool names in order, with the same input schemas and the
  read-only and non-destructive hints. It also passes the Inspector's `--strict` schema-portability
  check.
- Every listed tool is called at least once.
- `verify_capsule` gives `"valid": true` only for the intact seal.
- Traversal and unknown capsule names are tool errors with the documented codes.
- No output carries the prompt, the command-line secret, the host, a fixture path or the Python
  environment path.
- The capsule tree is unchanged afterwards.

The job uploads the call transcript as an artifact, with the fixture and Python paths replaced. It
runs when any of these change: the evidence server, its `nova mcp serve` entry, the modules it reads
capsules and verifies seals with, these tests, or the pin. It is not part of `ci-ok`.

## Not in this slice

The following are **not implemented**: cross-run lineage from the registry, a content-level diff, any tool that returns
prompt or response content (even with an opt-in), the Streamable HTTP transport, and
`subscriptions/listen`. The time limit bounds how long a client waits, not the work: a call
past the limit keeps reading on its worker until its read returns, and the server refuses tool
calls (`busy`) until then.
