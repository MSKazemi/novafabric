---
name: novafabric-audit
description: Use when a user wants to audit, check or compare recorded agent runs (Run Capsules) without changing them — "audit my agent runs", "is this capsule tampered with", "does this run's seal verify", "list my capsules", "what does NovaFabric say happened in run X". Read-only. Answers separate recorded evidence, derived inference and unknown or unsupported operations. Needs NovaFabric's MCP evidence server (experimental); never replays, redacts, deletes or shows prompt text.
---

# Audit recorded agent runs with NovaFabric (read-only)

This skill answers questions about Run Capsules that already exist on disk. It reads; it never
changes a capsule, re-runs an agent, or shows prompt or response text. **Experimental**: it
rests on the MCP evidence server (`nova mcp serve`, new in v0.110.0), whose tool names and
result fields may still change.

## Tools you may use

Use only these seven read-only MCP tools (NovaFabric v0.110.0 has these three listed in
`tools/list`: `list_capsules`, `get_capsule_summary` and `verify_capsule`; v0.111.0 adds
`diff_capsules` and `get_capsule_lineage`; `verify_bundle` and `replay_support` are newer still; use only the tools
the server actually lists). If the server is not registered, say so and offer
the setup in the `novafabric-instrument` skill (step 8); do not register it unasked.
Claude Code names them `mcp__<server name>__<tool>`, for example
`mcp__novafabric-evidence__list_capsules`.

| Tool | Arguments | Use it to |
|---|---|---|
| `list_capsules` | `root`, `cursor`, `limit` | find capsules; `sealed` only means a seal is present |
| `get_capsule_summary` | `capsule`, `root` | read allowlisted manifest fields; it does **not** verify the seal |
| `diff_capsules` | `capsule_a`, `capsule_b`, `root_a`, `root_b` | compare two manifests' claims (fields, evidence file names, digest changes); verifies no seal |
| `get_capsule_lineage` | `capsule`, `root`, `cursor`, `limit` | read the capsule's own lineage edges and run links (structure only); verifies no seal |
| `verify_capsule` | `capsule`, `root` | check the seal offline; only `valid: true` means it checked out |
| `verify_bundle` | `bundle`, `root` | check one Evidence Bundle `.zip` in a scope directory offline; without an operator trust list, `valid: true` does not show who signed it |
| `replay_support` | `capsule`, `root` | see which replay modes are blocked, unknown or have no known blocker, with reason codes; runs nothing, and "no known blocker" is not a promise that a replay reproduces |

`capsule` is the directory name exactly as `list_capsules` returned it. Without the MCP
server, the CLI equivalents are `nova validate <capsule-dir>` and `nova verify <capsule-dir>`:
they do not change the capsule, but they can send events NovaFabric is configured to send:
`nova validate` emits `capsule.validated` when `NOVA_EVENTS_*` is set, and a failed `nova verify`
raises a critical `ops.seal.verify_failed` alert, naming the capsule's path, when
`NOVA_ALERTS_*` is set. Only the MCP tools have no side effects; prefer them, and before a CLI
check tell the user it may notify whatever their event or alert settings point at.

## Hard limits

- Never run `nova replay`, `nova redact`, `nova seal`, `nova capture`, `nova export-evidence`
  or any command that deletes, rewrites or publishes. A replay in `mocked` mode re-runs the
  agent; a redaction rewrites the capsule and breaks its seal. If the user wants one, say what
  it would change and ask first.
- Never add `--write` to `nova validate`: with `--schemas` it stores its verdicts in the
  `tool-calls.jsonl` of an unsealed capsule, which changes the evidence.
- Never ask the server for, or paste, prompt or response bodies, tool arguments, the command
  line, host names or absolute paths. The server withholds them (`withheld_fields`); do not
  look for them in the capsule files either.
- `diff_capsules` compares what two manifests claim: summary fields, and which evidence files
  are on one side only or have a different digest. It opens no evidence file and verifies no seal,
  so call `verify_capsule` on both sides before relying on a difference or a match.
- `get_capsule_lineage` shows only the lineage recorded inside the capsule, never the registry's
  cross-run lineage, and leaves out free-form blocks and any value not of its field's form,
  naming each in `withheld_edge_fields`.
- There is no MCP tool for cross-run lineage, running a replay, export or a content-level diff. Say "unsupported
  here" instead of approximating one with another tool.

## Flags that lower what you may say

A newer server returns these; an older one omits them, which says nothing either way.

- `capture_incomplete: true` or `capture_tampered: true`: the record is not complete or not
  trustworthy. Say so first. Do not report a `fields.status: success` as the run having succeeded.
- `tampered: true`: the seal was removed and no record explains it. Say that first; do not
  describe the capsule as merely unsealed.
- `seal_check` from `get_capsule_lineage`: only `seal_check: match` says the edges are the sealed
  ones. With modified, missing, not_covered, seal_invalid or seal_removed no edges come back: report that, not
  "no lineage".
- `not_covered_by_seal` from `verify_capsule`: files it names were added after sealing, even
  when `valid: true`.

## Procedure

1. `list_capsules` (page with `next_cursor` if asked about "all"). `count` is the size of
   one page, so add it up over the pages you read. Report that total and
   `skipped_unaddressable`, the capsule directories it could not name.
2. For each capsule in question: `get_capsule_summary`, then `verify_capsule`. Do both; a
   summary is not a verification.
3. Answer in the three-part form below. Every sentence belongs in exactly one part.

## Answer format: three parts, always

**Recorded evidence** — what a tool returned, quoted by field name: `valid`, `sealed`,
`signature_ok`, `capsule_binding_ok`, `errors`, `identity_trust`, `unanchored_claims`,
`fields.status`, `fields.model_call_count`, `evidence_files`. Say which tool returned it.

**Derived inference** — what you conclude from the recorded evidence, marked as inference
("so the capsule was edited after sealing"). Name the field it rests on. Never state an
inference as if a tool had said it.

**Unknown or unsupported** — what the evidence cannot tell: who signed (the identity is
`self-asserted` unless a CA is pinned, and `verify_capsule` consults none; it is `none` when
the signature did not verify), trusted time
(`timestamp_trust: absent` means none), whether the agent's behaviour is reproducible,
anything in withheld fields, and every operation without a read-only tool.

### Example: tampered capsule

`verify_capsule` on a capsule edited after sealing (a real result has more fields, and the
wording of each `errors` entry is the server's, shortened here):

```json
{"valid": false, "sealed": true, "capsule_binding_ok": false, "errors": ["model-calls.jsonl: …"]}
```

- **Recorded evidence:** `verify_capsule` returned `valid: false` and `capsule_binding_ok: false`;
  `errors` names `model-calls.jsonl`.
- **Derived inference:** an evidence file differs from what was sealed. Whoever changed it is
  not known; the capsule is not trustworthy as evidence of the original run.
- **Unknown or unsupported:** what the change was, and when. The server reads no prompt text
  and `diff_capsules` reports only which files' digests differ, never what changed inside them.
  Do not "repair" the capsule.

### Example: zero recorded model calls

`get_capsule_summary` on a run that made no model calls:

```json
{"fields": {"status": "success", "model_call_count": 0}, "sealed": false}
```

- **Recorded evidence:** `fields.model_call_count` is `0`; `sealed` is `false`.
- **Derived inference:** the capture recorded no model calls. That may be true, or the agent's
  client was not on a hooked path.
- **Unknown or unsupported:** whether the agent really made no calls, and any replay claim. A
  replay of a run with zero recorded calls compares nothing: it cannot show that the run
  reproduces. Do not call it "faithful" or "verified". Without a seal, nothing here is
  tamper-evident either.

## What a passing result does and does not say

`valid: true` from `verify_capsule` means the DSSE signature, the seal-to-directory binding,
the evidence digests, the capsule id, any carried inclusion proof and any RFC 3161 token
checked out offline. It does **not** say
who signed, that the time is trusted, or that the agent behaved well. Report
`identity_trust` and `unanchored_claims` with it. For anchored checks the user runs
`nova verify --ca-bundle … --tsa-ca-bundle …` themselves.
