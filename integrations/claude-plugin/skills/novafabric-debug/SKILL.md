---
name: novafabric-debug
description: Use when a user wants to debug why a recorded agent run (Run Capsule) failed, looks incomplete, or does not verify — "why did this capture fail", "my capsule won't verify", "no model calls were recorded", "what status did run X end with". Read-only triage from the MCP evidence server's summary and verification results. Separates recorded evidence, derived inference and unknown or unsupported; never replays, redacts or shows prompt text.
---

# Debug a recorded agent run with NovaFabric (read-only)

Triage for a Run Capsule that failed, is incomplete or does not verify. It reads only. It
never re-runs the agent, rewrites the capsule or shows prompt or response text. **Experimental**:
it rests on the MCP evidence server (`nova mcp serve`, new in v0.110.0), whose tool names and
result fields may still change. For a plain "is it intact" question use `novafabric-audit`.

## Tools you may use

Only the read-only tools `list_capsules`, `get_capsule_summary`, `diff_capsules`,
`get_capsule_lineage`, `verify_capsule` and `verify_bundle` of the `novafabric-evidence` MCP server (Claude Code names them
`mcp__novafabric-evidence__<tool>`), or the CLI `nova validate <capsule-dir>` and
`nova verify <capsule-dir>`: they do not change the capsule, but they can send events NovaFabric is configured to send:
`nova validate` emits `capsule.validated` when `NOVA_EVENTS_*` is set, and a failed `nova verify`
raises a critical `ops.seal.verify_failed` alert, naming the capsule's path, when
`NOVA_ALERTS_*` is set. Only the MCP tools have no side effects; prefer them, and before a CLI
check tell the user it may notify whatever their event or alert settings point at. If the server is not registered, say so and point to the
`novafabric-instrument` skill (step 8); do not register it unasked.

Do **not** run `nova replay` (its default `mocked` mode re-runs the agent, and other tools it
calls may run live), `nova redact` (rewrites the capsule, breaks the seal), `nova capture`
or anything that deletes or publishes. If the user wants a replay, explain what it would run
and ask first. Never add `--write` to `nova validate`: with `--schemas` it stores its verdicts
in the `tool-calls.jsonl` of an unsealed capsule, which changes the evidence.

## Procedure

1. `get_capsule_summary` for the capsule. Note `fields.status`, the call counts, the times, and
   `withheld_fields`. If the call returns `isError`, read `error.code`:

   | `error.code` | What it records | Next step |
   |---|---|---|
   | `capsule_not_found` | no directory of that name in scope | `list_capsules`, copy the name exactly |
   | `ambiguous_capsule` | two scope directories hold that name | pass `root` |
   | `capsule_unreadable` | the manifest is a link, special file, too large, or not valid | tell the user; do not guess its content |
   | `bundle_not_found` | no `.zip` of that name in scope (from `verify_bundle`) | check the file name with the user |
   | `ambiguous_bundle` | two scope directories hold that bundle name | pass `root` |
   | `bundle_unreadable` | the file or the trust list cannot be used | tell the user; do not unpack it |
   | `scope_unreadable` | a scope directory cannot be read (from `list_capsules`) | tell the user; do not report that there are no capsules |
   | `outside_scope` | the name resolves outside the scope directories (a symbolic link, or a path) | tell the user; do not follow it |
   | `invalid_argument` | an argument has the wrong type, form or range | fix the call; pass the name exactly as listed |
   | `response_too_large` | the result exceeded the server's size limit | ask the user; do not work around it by reading files |
   | `timeout` or `busy` | the server hit its per-call limit, or a timed-out call still runs | retry later, or restart the server |
   | `internal_error` | the tool failed; details are only in the server's log | tell the user to check that log |

2. `verify_capsule`. Read `errors` literally. `sealed: false` is the expected result of a
   capture made before sealing was set up. It is not evidence of tampering, but it cannot rule
   out a seal that was removed either.
3. Answer in three parts, each sentence in exactly one:
   - **Recorded evidence:** fields a tool returned, named, with the tool.
   - **Derived inference:** conclusions, marked as inference, naming the field they rest on.
   - **Unknown or unsupported:** what the evidence cannot show.

## Reading common cases

| Recorded evidence | Inference you may draw | Still unknown |
|---|---|---|
| `capture_incomplete: true` | the capture stopped part way; other fields, `fields.status` included, may be wrong | what was not recorded |
| `capture_tampered: true` | the workload tampered with the capsule while it was recorded | which records to believe |
| `tampered: true` | the seal was removed with no record of why; this is not an unsealed run | who removed it, and what was changed |
| `fields.status` is not `success` | the captured command did not end cleanly | why; the error text is withheld |
| `fields.model_call_count: 0` | no model call was recorded | whether the agent made none, or the client was not hooked |
| `sealed: false`, `valid: false`, error says no seal | the capture was not sealed | nothing here is tamper-evident |
| `capsule_binding_ok: false` and an error names a file | that evidence file differs from the sealed digest | who changed it, and when |
| `evidence_files` lacks a file you expect | partial provenance | whether it was never written or was removed |

For a "no model calls recorded" capsule, suggest that the user read `nova capture --help` and
run `grep -c 'hook install failed' <capsule>/outputs/stderr.txt` themselves, then tell you the
count. Do not open or read that file: the workload's stderr can hold prompt text, model output
or secrets. Do not claim a replay or a fidelity result for such a capsule: with
zero recorded calls a replay compares nothing.

## Limits to state

- Withheld by design: prompts, responses, tool arguments, command line, host, paths.
- `verify_capsule` is offline and self-contained: signer identity is `self-asserted` and time is
  untrusted unless the user runs `nova verify --ca-bundle … --tsa-ca-bundle …`.
- `diff_capsules` compares two manifests' claims (summary fields, evidence file names and
  digest changes), not content, and verifies no seal.
- `get_capsule_lineage` shows the capsule's own lineage edges and run links, structure only.
- No cross-run lineage, replay, export or content-level diff tool exists in the server; say "unsupported
  here" and offer the CLI only as something the user may choose to run.
