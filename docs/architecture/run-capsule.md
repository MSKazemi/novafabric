# Run Capsule anatomy

[Architecture, as built](README.md) › Run Capsule

> Verified against code on 2026-11-27; the list of files added in some runs was completed on 2026-12-24.

A Run Capsule is a plain directory named by a ULID. It holds what NovaFabric
recorded about one execution. You can copy it, archive it, attach it to a ticket or
verify it without a server, an account or a database.

**Maturity:** works today. `nova validate` checks `capsule.yaml` against the
packaged schema `src/novafabric/schemas/run-capsule.schema.json`
(`schema_version` 0.1.0). The repo-root `schemas/run-capsule.schema.json` is the
v1.0 *target* schema and is not yet in force (ADR-0223). The format is not frozen
until that v1.0 freeze, but changes are additive and optional, so older capsules
stay valid.

![How a Run Capsule is assembled, file by file](../assets/architecture/capsule-assembly.svg)

## Where capsules live

| Setting | Default | Resolved by |
|---|---|---|
| `NOVAFABRIC_CAPSULE_DIR` | — | `_paths.py:default_capsule_dir` |
| `NOVAFABRIC_HOME` | `~/.novafabric` | `_paths.py:nova_home` |
| Effective capsule root | `$NOVAFABRIC_HOME/capsules/` | |
| Per-run base directory | `nova capture -o/--output-dir <dir>`; the capsule lands in `<dir>/<ULID>/` | `cli/capture.py`, `capture/capsule.py:CapsuleWriter` |

The run ID is a 26-character [ULID](https://github.com/ulid/spec)
(`capture/_ulid.py`; schema `$defs/Ulid`). ULIDs sort by creation time, so a
directory listing is already in chronological order.

## The files, in write order

`CaptureOrchestrator.run` in `capture/orchestrator.py` writes the files in this
order. A failed run gets the same set of files. Rows 2 to 10 run after the
workload, so they treat the capsule as untrusted input (see
[After the workload runs](#after-the-workload-runs-the-capsule-is-untrusted-input)).

| # | Path | Holds | Written by |
|---|---|---|---|
| 1 | `inputs/`, `outputs/` | `inputs/` is created empty (capture does not populate it today; the manifest's `inputs` list is `[]`). `outputs/` holds process output and media blobs — the workload's own output files are **not** copied in | `capture/capsule.py:CapsuleWriter.open` |
| 1 | `model-calls.jsonl` | LLM call records, keyed with OTel GenAI attributes (`gen_ai.request.*`, `gen_ai.response.*`); a call made through the OpenAI/Anthropic SDK also leaves one `transport` record per HTTP attempt (see [Model-call record roles](#model-call-record-roles)) | hooks, through `CapsuleWriter` |
| 1 | `tool-calls.jsonl` | One record per tool invocation | hooks, through `CapsuleWriter` |
| 1 | `trace.jsonl` | Execution spans, including the root span | hooks and orchestrator |
| 1 | `assets.jsonl` | References to registry assets the run consumed | hooks, through `CapsuleWriter` |
| 2 | `outputs/stdout.txt`, `outputs/stderr.txt` | Process output — each file is written only when its stream is non-empty | orchestrator |
| 2 | `outputs/<sha>.<ext>` | Media blobs, content-addressed | `capture/media.py` |
| 3 | `env.lock` | Environment snapshot: `mode` (`deterministic` or `best-effort`), host, Python interpreter, installed packages | `capture/env.py:capture_environment` |
| 4 | `replay.yaml` | Replay policy (`schemas/replay-policy.schema.json`); capture writes a minimal policy, which you can extend | `capture/replay.py:minimal_replay_policy` |
| 5 | `capsule.yaml` | The run manifest, redacted as a data structure before it is written. This first write also carries `metadata.capture_incomplete`, which only row 9 removes (see [If a capture stops part way](#if-a-capture-stops-part-way)) | orchestrator |
| 6 | `lineage.jsonl` | Typed lineage edges for this run | `lineage/_writer.py:LineageWriter` |
| 7 | `capture-health.json` | Dropped-event counts, only when the recorder dropped events — the orchestrator's own and those the workload process handed off at exit — or when the workload tampered with a capsule path (`tampered_entries`). Written before the residual pass, so it is scanned and listed in `evidence_digests` | `capture/event_recorder.py:EventRecorder.finalize_health`, `capture/workload_health.py` |
| 7 | `replayability.json` | What a strict mocked replay would do with the capsule (experimental; see the next table). Written for every finalized capsule, before the residual pass, so it is scanned and listed in `evidence_digests` | `capture/finalize.py:write_replayability` |
| 8 | `redaction-proof.json` | The secret-scan proof (see below), written once after the residual pass | `capture/secrets.py:SecretScannerV0` |
| 9 | `capsule.yaml` (rewritten) | The manifest again, now with `evidence_digests` | `capture/finalize.py:finalize_capsule`, `evidence_digests` |
| 10 | `.seal/manifest.dsse`, `.seal/manifest.dsse.tsr`, `.seal/log-entry.json` | The seal, only when NovaSeal is configured | `capture/finalize.py:seal_capsule` |

These files appear only in some runs:

| Path | When |
|---|---|
| `network_events.jsonl`, `file_events.jsonl`, `human_approvals.jsonl` | When the event stream has at least one record (`capture/event_recorder.py`). The manifest then carries the matching optional `network_events_ref`, `file_events_ref` or `human_approvals_ref` (each a fixed file name; `capture/orchestrator.py:_event_stream_refs`). Before this release those three keys were missing from the closed capsule schema, so `nova validate` rejected any capsule that had one — for example a run with a single instrumented HTTP call to a model endpoint |
| `state_transitions.jsonl`, `memory_operations.jsonl`, `guardrail_events.jsonl`, `evaluator_events.jsonl`, `reranker_events.jsonl`, `vector_retrievals.jsonl` | When such an event is recorded: by the workload through `novafabric.capture.record` (`state_transition`, `memory_operation`, `guardrail`, `evaluator`, `reranker`, `vector_retrieval`, `wrap_retriever`), or by an adapter or the OpenTelemetry import that has that event (`capture/event_recorder.py`) |
| `gateway_receipts.jsonl` | Experimental: only when your code calls `novafabric.capture.record.gateway_receipt`; each line is an [AI gateway receipt](../gateway-receipts.md) |
| `tool-permission-events.jsonl` | Only when an SDK or other writer calls `CapsuleWriter.append_tool_permission_event`. `nova capture` has no source of these decisions |
| `a2a-tasks.jsonl`, `agentcore-invocations.jsonl`, `bedrock-traces.jsonl` | Written by the A2A adapter (`adapters/a2a.py`) and the Amazon Bedrock adapter (`adapters/bedrock_agentcore.py`: `agentcore-invocations.jsonl` for AgentCore, experimental, and `bedrock-traces.jsonl` for Bedrock Agents Classic): how much of each body is kept follows the capture level |
| `capture-health.json` | When the recorder had to drop events, or when records were discarded because they came through an inherited thread scope while another run was live. Its absence means nothing was dropped and no such record was written, up to the residual pass, unless `capsule.yaml` has `metadata.capture_health_not_written`: the report was due and could not be written. A framework-adapter or `@agent` capture writes its own when it is released, and lists under `unattributed_events` the dropped events that no single capture owned. It also lists under `discarded_ambiguous_events` (additive, optional, per stream, counts only; a subset of `unattributed_events`) the records that came through a thread scope that the thread only inherited when it was started inside a capture, while another run was live. A long-lived worker started inside one run that later serves another run's job cannot be told from the first run's own thread, so such a record is written to neither capsule, and every live run counts it and reads `scoped-truncated`. This covers model, tool, trace and other capsule-writer records and the recorder's own events, and it holds for a plain child thread of a run too while another run is live. Hand the job's context to such a worker (`contextvars.copy_context().run`), or use an executor, to file its records where they belong; neither is ever discarded. A capture that covers the whole process (`nova capture`) is not another run for this purpose, so it does not make a thread of a run ambiguous; but when a record is discarded, the whole-process capture is marked incomplete too (it may have been the process's own record), counts it in `dropped_events`. In one Python process its wire marker reads `scoped-truncated` (read before release); under `nova capture` the visible effect is that count, filed under the `workload` source, because the orchestrator does not read the wire marker and `discarded_ambiguous_events` is not handed over. Two limits are not detected and not fixable by this rule, because the check then sees one capture and takes it for the case where a capture is alone: a run B that queues a job to a worker started inside run A and ends before it runs has its content filed into A, which reads only `installed-contended` with no count; and with a whole-process capture and one run A, a worker started inside A that serves a job of the workload itself is filed into A and is missing from the whole-process capsule. The same holds for an `asyncio` consumer task or one copied context shared between runs. Written before that pass (since v0.105.0; v0.104.0 wrote it after sealing, unbound), so it is scanned and listed in `evidence_digests`; an event dropped after the digest map was computed cannot be added without breaking the seal, so capture logs a warning for it instead. `dropped_events` covers both processes of a `nova capture` run: the hooks run in the workload's own Python process, which writes its counts to a hidden `.capture-health.workload.<pid>.json` at exit (capsule stream names only: a loss an `@agent` or adapter inside the workload counts under another name, such as `capsule`, is logged but not handed off); `nova capture` merges and deletes those files just before writing `capture-health.json`. A `nova api-proxy` that runs in the capture keeps files of the same prefix (one for itself, one for each call it has not recorded yet and one for each answer whose client has not used its proof), which are merged and deleted with them. The additive optional `uncertain_events` object is the share of `dropped_events` that may have been recorded after all, because that proxy had to forget more than 10,000 unused proofs. When the workload dropped anything, the additive optional `sources` object splits the total into `orchestrator` and `workload`, and `sources_note` says the `workload` counts are self-reported and unverified. A hand-off is written by the recorded process, so it is untrusted: only the capsule's own stream names (`capture/streams.py:CAPSULE_STREAMS`) and counts up to 10⁹ are accepted (any other hand-off file is ignored and logged), each merged total is capped at 10⁹, and a hand-off can only add to the orchestrator's counts, never lower them. A workload process that ends with `os._exit` or is killed hands off nothing. When an opt-in emitter could not be set up at all (`--emit-spool` with an unusable spool directory), the additive optional `disabled_emitters` object maps its stream to the exception's type name, and `dropped_events` counts the one event already lost; nothing more was attempted. |
| `file-effects.json` | `nova capture` of a Python workload (ADR-0321 amendment, works today): the paths the workload's Python processes opened for writing (a CPython audit hook on `open`) and each file's state after the run (`sha256:` digest, or `absent`, `not_regular`, `too_large`, `unreadable`) — never contents. `complete: false` with a `reason` when a process ended without handing off its writes, or a cap was hit (1,024 paths per process, 4,096 per run). A container or batch runner writes none (its paths name another filesystem). Each observed process writes hidden `.file-effects.workload.<pid>.started` / `.json` hand-off files, which `nova capture` merges and deletes; they are self-reported by the recorded process. Scanned and listed in `evidence_digests` like every other file. Mocked replay compares it ([Fidelity verdict](replay-modes.md#fidelity-verdict-adr-0321-experimental)) |
| `replayability.json` | Every capsule finalized by `nova capture`, a framework adapter, the `@agent` decorator or OpenTelemetry import (experimental): what a strict mocked replay would do with the capsule — `replayable` (`full` · `partial` · `none`), `strict_mocked` (`start` · `refuse`), the refusal it would record, and per-surface counts and reason codes. Classified from the redacted streams by the replay's own predicates, before the residual pass, so it is scanned and listed in `evidence_digests`. Absent on older capsules (unknown); replay never reads it. See [Replayability at capture time](replay-modes.md#replayability-at-capture-time-experimental) |
| `c2pa-manifest.json` | `nova capture --mark-provenance` |
| `otel-genai-spans.json` | `nova capture --emit-otel-genai`. Written by the orchestrator (`capture/orchestrator.py:_emit_otel_genai_spans`) after `capsule.yaml` is first written and before finalization, so it is scanned by the residual pass and listed in `evidence_digests`; `nova verify` on a sealed capsule fails if it is edited. Capsules written by earlier releases have the file outside `evidence_digests` (written after the seal), and `nova verify` reports it there as not covered by the seal |
| `redaction_manifest.json` | `nova capture --pii-subject` (experimental, ADR-0314): one entry per protected span |

Other commands add files to a capsule after capture. They are not part of the
write order above; a file written after the digest step is not in
`evidence_digests`, and `nova verify` on a sealed capsule reports it as not covered by the seal:

| Path | Written by |
|---|---|
| `energy-receipts.jsonl` | `nova energy attest` (`energy/_attribution.py:write_receipts`) and the SLURM runner's sacct receipt (`runners/_slurm_energy.py`); experimental |
| `attestations.jsonl` | `nova evidence attest-replay --anchor` appends one signed record per re-performance attestation (`cli/evidence.py`); experimental |
| `scores.jsonl` | evaluation scores appended to the capsule (`eval/scores.py:SCORES_FILENAME`) |
| `comments.jsonl` | the per-capsule comment log (`capsule/comments.py:COMMENTS_FILENAME`) |
| `energy-samples.jsonl` | `energy/_sampler.py:EnergySampler`, an experimental library sampler that `nova capture` does not start; `nova energy attest` reads it |
| `recovered.json` | `nova doctor --recover`, for a capture that was stopped before its secret scan (`_capsule_incomplete.py`) |

### If a capture stops part way

**Works today.** A `nova capture` process can stop at any row of the write order:
killed with SIGKILL (no signal handler runs, nothing is cleaned up), or a write
that fails because the disk is full. A capsule left behind like that never passes
as a finished run:

- **Every whole-file write is atomic.** `capsule.yaml`, `env.lock`, the proof and
  every other file written whole go to a temporary file in the same directory, are
  `fsync`ed, and are renamed over the target (`_capsule_fs.replace_capsule_file`).
  A write that fails removes its temporary file and leaves the previous file, so a
  manifest is never truncated.
- **The first `capsule.yaml` (row 5) says it is not final.** It carries
  `metadata.capture_incomplete` (a free-form `metadata` string, so the schema is
  unchanged). Only the final manifest (row 9), written after `redaction-proof.json`
  and the evidence digests, drops it; the seal (row 10) signs that final manifest.
- **What the commands report:**

| Where the capture stopped | What is on disk | `nova validate` | `nova verify` |
|---|---|---|---|
| Before row 5 (during the workload, or before the manifest) | the streams, no `capsule.yaml` | exit 1: `incomplete capsule: ... has no capsule.yaml` | exit 1: `incomplete capsule: no capsule.yaml` |
| Rows 5–9 | `capsule.yaml` with `metadata.capture_incomplete` | exit 1: `the capture did not finish writing this capsule` | exit 1: `incomplete capsule` (`--json`: `"capture_incomplete": true`) |
| Row 10 (sealing configured) | the final manifest, a partial `.seal/` | passes: the evidence is complete | exit 1: a partial seal does not verify |
| After row 10 | a finished capsule | passes | passes when sealed |
| Not by `nova capture`: the marked manifest sealed some other way | the marker and a sound `.seal/` | exit 1 | exit 1: `incomplete capsule`, since v0.124.0 (v0.122.0 and earlier pass it) |

An Evidence Bundle exported from a capsule that carries the marker fails `nova verify
<bundle>.zip` and `POST /api/evidence/{bundle_id}/verify` with the same `incomplete capsule`
line, since v0.124.0 (v0.122.0 and earlier pass it).

- **Where it shows.** `nova serve` adds `"capture_incomplete": true` to such a run in
  `GET /api/runs`, `GET /api/runs/search` and `GET /api/runs/{run_id}` (the `status` is
  left as recorded; see the [API reference](../api-reference.md)). `nova replay` and
  `nova diff` still run on an incomplete capsule, but first print one
  `warning: <capsule>: incomplete capsule: ...` line on stderr. One module, `novafabric/_capsule_incomplete.py`, is
  the definition every one of these readers uses.
- **A capture killed before row 5 holds raw content, until you recover it.** The streams
  are redacted just before `capsule.yaml` is first written, so a capsule that holds data
  and no `capsule.yaml` was never scanned. While it is unfinished its directory is `0700`
  and its four first streams `0600`, when the workload runs as the same user (the local
  runner); a finished capsule has the usual modes. `nova doctor --recover` redacts it
  (where the run had maskers or `--pii-subject`, it withholds the files instead), and
  leaves alone a run that may still be alive or that a legal hold or WORM lock covers (see
  the [CLI reference](../cli-reference.md#nova-doctor---recover)). Until then the
  evidence, RO-Crate, C2PA and compliance exports refuse it, and so do `nova graph agent`,
  `nova kg ingest`, `nova cost estimate` and `nova eval offline` when the run's lock file is
  beside it (a capsule killed by an older version has none). `nova replay`, `nova diff` and
  `nova serve` do not open a capsule without a manifest. Other tools that read the files
  directly are not stopped.
- **Which call a killed capture was** (experimental). A framework adapter writes one line into the
  run's lock file, `.<run_id>.capture.lock`, when it starts: `call framework=ray logical_id=...
  parent_run_id=...`. Only these three keys are allowed, each in a fixed form without content. The
  incomplete-capsule message, `nova doctor --recover` and the Ray attempt report read it. It is a
  claim of the recording process, outside any seal. Without a whole, valid line the call is not known.
- **A stream append never leaves half a record.** The JSONL streams are appended
  to, not replaced, by more than one process (the capture orchestrator, the workload's
  own hooks, the API and MCP proxies). Each capture writer holds an advisory exclusive
  `flock` on the stream while it appends (waiting at most 2 s, so a process that never
  lets go cannot stall capture), so records never interleave. If an append fails part
  way (the disk fills mid-record) or is interrupted, the partial bytes are cut off
  again before the failure is reported (the record is counted as dropped in
  `capture-health.json`), so the next record starts on its own line
  (`capture/_line_append.py`). Without the lock (Windows, a filesystem that refuses
  `flock`, or the 2 s wait ran out) the cut is made only when no other process appended
  after the partial bytes. A stream that still ends in a partial record (no newline at
  its end, not valid JSON: a capsule from an older version, or a process killed
  mid-write) is reported: `nova validate` fails with `<stream>: the last line is a
  partial record ...` (exit 1), `nova replay` and `nova diff` print one `warning:` line
  on stderr, and `nova serve`'s run detail skips the line and lists it under the
  additive `unparsed_lines` field (`{"model-calls.jsonl": 1}`) instead of failing; the
  forensics timeline lists skipped lines as a gap. A whole line that is not a JSON object
  (a record glued onto a partial one by a writer that does not take the lock, or a bare
  value such as `null`) fails
  `nova validate` (exit 1) in the strict streams `scores.jsonl`, `comments.jsonl`,
  `attestations.jsonl` and `lineage.jsonl` (the score and comment readers, `nova diff` and
  the query indexer refuse a `scores.jsonl` or `comments.jsonl` holding one;
  `attestations.jsonl` holds evidence records only its append path writes), and so does
  a strict stream that is present but unreadable. A JSON object that is not a
  valid record is not caught by this check. In any
  other capsule-root `*.jsonl` stream it is an advisory warning
  (`<stream>: N line(s) are not valid JSON objects (first at line M)`, exit 0) that names the
  lines and says that the record of the run is not complete. A stream that cannot be read, and
  `*.jsonl` files past the 64 that are looked at, are warned about too, and no report calls
  such a run complete.
  The capsule's other append-only streams are appended to the same way, and opened
  without following links: `assets.jsonl` (also written by the registry's
  asset-consumption record), `scores.jsonl`, `comments.jsonl`, `attestations.jsonl`,
  `energy-samples.jsonl` (one append per flushed batch; while flushes fail at most
  16 batches are kept, the oldest samples beyond that are dropped and one gap record
  with `dropped_samples` is written by the next flush that succeeds), `a2a-tasks.jsonl`
  and the `lineage.jsonl` edge a capsule migration adds.
  Before an append, the writer reads the stream's last byte under the lock. When a
  process was killed mid-record and the stream does not end in a newline:
  - a stream whose readers skip a line that is not JSON (the capture streams,
    `assets.jsonl`, `energy-samples.jsonl`, `a2a-tasks.jsonl`) gets a newline first,
    in the same write as the record. The interrupted bytes become a line of their own
    and the new record stays whole. `nova validate` then reports that line as the
    warning above; while it was the final line it was an error.
  - a stream whose reader rejects any line that is not JSON (`scores.jsonl`,
    `comments.jsonl`, `attestations.jsonl`, the migration's `lineage.jsonl` edge)
    refuses the append (`<stream>: the last line is a partial record ...; nothing was
    written`), so the log stays readable: the score and comment readers skip a
    partial *final* record and still reject any other invalid line. The append is
    also refused when the last line cannot be read back to be checked (a stream its
    owner may write but not read) or when another writer holds the lock for over 2 s.
    A score submission is refused the same way (a busy lock is temporary: the score
    endpoints answer 503 with `Retry-After: 2`), and `nova migrate` refuses a source
    whose strict stream ends in a partial record before it copies anything.
- **A full disk is an error, never a silent gap.** `ENOSPC` (or `EDQUOT`) from a
  capsule write ends the capture: the library raises `OSError`; `nova capture`
  prints one `✗ nova capture stopped: No space left on device (errno 28) ...` line
  and exits 1.

`tests/capture/test_partial_capture_never_validates.py` pins each row of `nova capture`
with real SIGKILLs and injected `ENOSPC` errors. Framework adapters and the `@agent`
decorator write their first manifest through the same function, so their capsules
carry the same marker until finalization ends.

### After the workload runs: the capsule is untrusted input

The workload writes into its own capsule, and with `--runner docker` the capsule
directory is bind-mounted read-write into the container (`runners/_docker.py`).
Anything the host-side finalisation then follows is a container-to-host write,
so from the moment the runner returns, capture treats the capsule as untrusted
(works today):

1. **Integrity check, before any host-side read or write**
   (`capture/tamper.py:inspect_capsule_after_workload`). Each capsule-managed path
   (every JSONL stream, `capsule.yaml`, `env.lock`, `replay.yaml`,
   `redaction-proof.json`, `capture-health.json`, `lineage.jsonl`,
   `file-effects.json`, `c2pa-manifest.json`, `redaction_manifest.json`,
   `outputs/stdout.txt`, `outputs/stderr.txt`, the `inputs/` and `outputs/`
   directories, the optional `outputs/media/` directory, and `.seal/`;
   `capture/tamper.py:_MANAGED_FILES`)
   is `lstat`-ed and never opened. A symlink, FIFO, socket or device there, a
   directory where a file belongs (or the reverse), or any `.seal/` at all is
   removed without being followed, the empty stream or directory
   `CapsuleWriter.open` made is recreated, and a finding is recorded. Then the
   **whole tree** is walked, one `openat(2)` + `O_NOFOLLOW` directory at a time
   (re-opened from the root, so a wide tree never exhausts descriptors), and
   every symlink, FIFO, socket and device at any depth is removed and recorded:
   NovaFabric never writes one, so each was planted. A directory nested more than
   64 levels deep (`MAX_SWEEP_DEPTH`) is not descended and is recorded as
   `not-swept`. A hard link (a regular file with `st_nlink > 1`) is kept and is
   not a finding: see step 2. If the capsule directory itself is no longer the
   one `CapsuleWriter.open` created (moved and replaced by a link, which only the
   local runner allows), capture writes nothing more.
2. **Every later write** goes through `novafabric._capsule_fs`: `CapsuleWriter`,
   the secret scanner, the masking pipeline, the `--pii-subject` stage
   (including `redaction_manifest.json`), the lineage writer, the event
   recorder, the C2PA marker and the seal writer replace a whole file by an
   atomic rename (`replace_capsule_file`, which replaces a planted link, FIFO or
   hard link instead of writing through it) or append with `O_NOFOLLOW |
   O_NONBLOCK` (`open_capsule_file_for_write`, which refuses a link or special
   file and gives a hard-linked file a private copy before appending). The
   capsule directory is **pinned** after step 1 (`pin_capsule_root`, by the
   `(st_dev, st_ino)` `CapsuleWriter.open` recorded): every later open under it
   opens the root `O_NOFOLLOW` and raises `CapsuleRootChangedError` if it is a
   link or a different directory, and `nova capture` then prints `✗ capture
   integrity: ...` and exits 1.
3. **Every later read** (the scanner, `evidence_digests`, the call counters, the
   usage roll-up, the spool re-emission) opens with `O_NOFOLLOW | O_NONBLOCK` and
   a regular-file check, so an entry planted after step 1 is never followed and
   never blocks.
4. **At the digest step** (`capture/finalize.py:finalize_capsule`), the tree is
   walked once more without following or opening anything; a link or special
   file found there was planted after step 1 and is appended to
   `metadata.capture_tampered` (`planted after the sweep: ...`) before the
   manifest is gated and sealed.

A finding marks the capsule **tampered** in three places:

| Where | What |
|---|---|
| `capsule.yaml` | `metadata.capture_tampered`, e.g. `model-calls.jsonl (symlink); inputs/pipe (fifo)`: the first 20 entries, then `and N more (M in total)`. Inside the signed manifest, so a seal binds it. `nova verify` and `nova validate` fail on it (exit 1). |
| `capture-health.json` | `tampered_entries`: `path`, `kind` (`symlink`, `fifo`, `socket`, `char-device`, `block-device`, `directory`, `regular-file`), `action` (`removed`, `removed-and-recreated`, `not-removed`, `not-swept`) and, for a link, `link_target` (redacted, never resolved). At most 1,000 entries. The file is written even when nothing was dropped. |
| `redaction-proof.json` | A target `<path>#tampered` per finding: `skipped: true`, `skip_reason: "stream_tampered: ..."`. The `#` suffix keeps it apart from the recreated file's own target. |

Capture is fail-open (ADR-0021): it still exits with the workload's exit code,
and prints `✗ capture integrity: ...` on stderr. A link the workload leaves
anywhere in the capsule, even one that stays inside it (say
`outputs/latest -> model.bin`), is tampering: no export format can represent it,
and before 2026-10-23 such a link at an unmanaged path survived capture.
`nova verify` and `nova validate` also fail any link or special file found in
the capsule later (planted after sealing), naming each one.
Residual limits: with the local runner a process the workload leaves running can
still race step 1. Steps 2–4 then refuse, replace or record what it planted,
never following it, but the capture may stop with an error instead of
finishing. And `kubectl cp` (the Kubernetes runner) runs before step 1, so its
own handling of links in the pod's capsule directory applies.

```mermaid
flowchart TB
    root["01J…ULID/"]
    root --> m["capsule.yaml<br/><i>manifest + evidence_digests</i>"]
    root --> s1["model-calls.jsonl"]
    root --> s2["tool-calls.jsonl"]
    root --> s3["trace.jsonl"]
    root --> s4["assets.jsonl"]
    root --> e["env.lock"]
    root --> r["redaction-proof.json"]
    root --> rp["replay.yaml"]
    root --> l["lineage.jsonl"]
    root --> rb["replayability.json"]
    root --> io["inputs/ · outputs/"]
    root --> seal[".seal/ (optional)"]
    seal --> d["manifest.dsse"]
    seal --> t["manifest.dsse.tsr"]
    seal --> le["log-entry.json"]
    m -. "sha256 of every file except<br/>capsule.yaml and .seal/" .-> s1 & s2 & s3 & s4 & e & r & rp & l & rb & io
    d -. "signs" .-> m
```

## The manifest: `capsule.yaml`

The schema requires `schema_version`, `run_id`, `created_at`, `finished_at`,
`duration_ms`, `status`, `command`, `capture_mode`, `novafabric_version`,
`working_directory`, `host`, the `*_ref` pointers to the files above,
`trace_root_span_id`, `inputs`, `outputs`, and the call counters
(`model_call_count`, `tool_call_count`, `mutating_tool_count`). `model_call_count`
counts logical model calls, not records (see below). Optional refs appear only
when their file exists: `content_provenance_ref` (`--mark-provenance`) and the
event-stream refs `network_events_ref`, `file_events_ref`, `human_approvals_ref`
(`capture/orchestrator.py:_event_stream_refs`). The schema also defines
`lineage_ref` and `attestations_ref`, but no capture path sets them: capture always
writes `lineage.jsonl` without a ref, only `nova migrate` adds `lineage_ref`
(`capsule_migration/_converter.py`), and `nova evidence attest-replay` appends
`attestations.jsonl` without one. The top level is closed (`additionalProperties: false`),
so every key a writer adds must be registered in all three schema copies
(`src/novafabric/schemas/`, `schemas/`, `ui/dashboard/src/data/schemas/`);
`tests/capture/test_event_stream_refs_schema.py` checks the event-stream refs
against the orchestrator and validates a real capture end to end.

`system_id` (**experimental**) is optional: the name an operator gives the system the run belongs to,
from `nova capture --system-id`, `NOVAFABRIC_SYSTEM_ID` or the `system_id=` argument of `@agent`
(`capture/system_id.py`). It is never derived from the machine or the framework, and an importer does
not set it. It is a declaration: the seal and a bundle signature cover it like the rest of
`capsule.yaml`, which shows who signed it, not that it is true. Absent means unknown.

### Which hooks were active (experimental)

`nova capture` cannot see into the workload's interpreter, so each Python process that loads the
hooks writes their names to a hidden `.capture-hooks.workload.<pid>-<random>.json`.
`nova capture` merges and deletes these files before it writes the manifest
(`capture/workload_hooks.py`). An older NovaFabric on the host does not know the files, so it does
not ask a newer one in the workload's image to write them. The result is a string in the free-form `metadata`, so the schema
is unchanged:

- `wire_capture_hooks`: the hooks at least one process had in place. An SDK hook is listed only
  when the SDK's method is really patched. A third-party hook is listed as `plugin`.
- `wire_capture: not-reported` or `none-active`, with `wire_capture_reason`, when there is none.
  A call count of `0` then does not mean that no call was made. When calls were recorded all the
  same (by `nova api-proxy`, or by an older NovaFabric in the image), the reason says so, and that
  others may be missing.

A runner that knows it loads no hooks (Kubernetes) writes `wire_capture: unavailable` instead. A
workload that never started gets no entry. The reports come from the recorded process, so they
are untrusted: only the known names are accepted, and nothing shows that a listed hook saw every
call.

### The `host` block

**Works today (since v0.105.0; v0.104.0 adapter and decorator capsules still carry
the hardcoded values below).** `capsule.yaml:host` is built by one function, `capture/env.py:host_info`, for every
capsule writer: `nova capture` (`CaptureOrchestrator`), the framework adapters
(`adapters/_capsule.py`) and the `@agent` decorator (`novafabric.sdk.agent`, in `sdk/agent.py`).
Before this was unified, adapter and decorator capsules wrote `arch: x86_64`,
`cpu_count: 1` and `memory_bytes: 0` whatever the machine;
`tests/capture/test_host_arch_is_never_hardcoded.py` now fails on any literal for
a measured host field.

| Field | Source | Limits today |
|---|---|---|
| `arch` | `capture/env.py:host_arch`, which `env.lock` and the OTLP importer also use: `platform.machine()` normalised (`aarch64` → `arm64`, `amd64` → `x86_64`) | an unmapped machine string is recorded as reported, never guessed |
| `os` | `platform.system()`, lower-cased | the schema allows only `linux`, `darwin` and `windows`; any other OS is recorded as `linux` |
| `cpu_count` | `os.cpu_count()` | `1` if it cannot be read |
| `memory_bytes` | `MemTotal` from `/proc/meminfo` on Linux, `sysctl hw.memsize` on macOS, `GlobalMemoryStatusEx` on Windows (`capture/env.py`) | `0` when the reader fails: read `0` as "not measured" |
| `python` | `platform.python_version()` | |
| `gpu` | — | always `[]` today: no GPU inventory is collected (`env.lock:hardware.gpus` is empty too) |
| `hostname_redacted` | — | always `true`; the hostname is never written to the manifest (`env.lock` keeps a SHA-256 of it). Slurm node names follow the same rule: `slurm.node_list_hash` |
| `runner` | `capture/orchestrator.py:_host_block` | **experimental** (ADR-0307, since v0.105.0). `nova capture` only; see below |
| `slurm` | `capture/env.py:slurm_context_from_env` | **experimental** (ADR-0307, since v0.105.0). Present only inside a Slurm job; see below |
| `kubernetes` | — | in the schema, never written |

These host fields describe the machine that ran `nova`. With `--runner docker`, `kubernetes`
or `slurm` the workload ran somewhere else, so `python`, `cpu_count` and `memory_bytes` (and
`env.lock`) are still the capturing host's, not the container's or the compute node's.

#### `host.runner` and `host.slurm` (experimental, ADR-0307)

**Since v0.105.0.** Which runner ran the workload, which image, and which
Slurm job.

| Field | Recorded when | Value |
|---|---|---|
| `runner.name` | every `nova capture` run | `local`, `docker`, `kubernetes`, `slurm`, `pbs` or `lsf`. Absent on adapter, `@agent` and OTLP-imported capsules, and on capsules from earlier versions |
| `runner.image.reference` | `docker`, `kubernetes` | the `image=` you passed, verbatim |
| `runner.image.image_id` | `docker` (and old dockershim clusters) | `sha256:<64 hex>`: what `docker image inspect` resolved the reference to |
| `runner.image.repo_digests` | when the runtime reports them | `<name>@sha256:<64 hex>`, the pullable pinned form. Docker: from `docker image inspect`; Kubernetes: the pod's `status.containerStatuses[0].imageID` |
| `runner.image.resolved_by` | with either digest | `docker-image-inspect` or `kubernetes-pod-status` |
| `runner.image.unresolved_reason` | instead of all three above | why no digest was recorded: the image could not be inspected, the pod was not found, or the tag pointed at a different image after the run than before it |
| `slurm.job_id` | `SLURM_JOB_ID` is set, or `--runner slurm` | the job id |
| `slurm.array_job_id`, `slurm.array_task_id` | array jobs | `SLURM_ARRAY_JOB_ID`, `SLURM_ARRAY_TASK_ID` |
| `slurm.restart_count` | Slurm restarted the job, for example with `scontrol requeue` (*since v0.124.0*) | `SLURM_RESTART_COUNT`, a whole number. All attempts of a job share `job_id`; this tells them apart. Slurm sets the variable only after a restart, so **absent means not reported, not 0**: the first attempt has none, and neither has a capsule from an earlier version or from `--runner slurm`, which submits with `--no-requeue`. To have a job requeued, [capture inside your own batch script](../../examples/hpc-slurm-job/README.md#a-requeued-job) |
| `slurm.partition`, `slurm.cluster` | when Slurm set them | `SLURM_JOB_PARTITION`, `SLURM_CLUSTER_NAME`. For `--runner slurm`: the partition only if you requested one, the cluster only on a multi-cluster site |
| `slurm.node_count` | when Slurm set it | `SLURM_JOB_NUM_NODES` |
| `slurm.node_list_hash` | when Slurm set it | `sha256:` + 16 hex of `SLURM_JOB_NODELIST`. Node names are hostnames, so they are hashed like `env.lock:host.hostname`. To check a node list, hash the same string |
| `slurm.source` | always | `environment` (read from the variables above) or `runner` (`--runner slurm`: the job `sbatch` created) |

The digest is never taken from the tag. Docker is asked before and after `docker run`: if the
tag resolved to different images at those two moments, neither can be attributed to the run
and no digest is recorded. Slurm context comes from those variables only, never from
`SLURM_*` by prefix, so accounts, submit directories and anything else a site exports under the
prefix stay out. Both blocks are inside `capsule.yaml` and pass the secret scanner like every
other manifest field.

**Not recorded:** Slurm node names in clear, step ids, accounts and QOS; the node list for
`--runner slurm`; PBS and LSF job ids (only `runner.name`); the Kubernetes namespace, pod and
node (`host.kubernetes` exists in the schema and is never written); the container's own
environment.

## Model-call record roles

**Works today** (ADR-0305, since v0.105.0). A call made through the OpenAI or Anthropic SDK
is recorded by two hooks: the SDK hook writes the **logical** record (the parsed response,
`io.novafabric.api_surface`), and the wire hook (`httpx`) writes one **transport** record
per HTTP attempt underneath it, with no response. Both are kept: the transport records are
the only evidence of SDK-internal retries (a 429 followed by a 200) and of what went over
the wire. Two optional `extensions` keys say which is which:

| Key | Value |
|---|---|
| `io.novafabric.record_role` | `logical` or `transport` |
| `io.novafabric.logical_call_id` | The `model_call_id` of the logical call: its own id on a logical record, the covering SDK record's id on a transport record (every retry of one SDK call links to the same id) |

A wire record with no SDK call around it (raw `httpx`, a non-SDK client) is `logical`.
An unmarked record is logical (adapter, API-proxy and OTel-ingest records carry no marker). One exception: a `nova api-proxy` record whose reply the captured client also recorded is read as a transport record of the client's call, so the call counts once.

Everything that counts or iterates model calls reads logical records only:
`model_call_count`, `nova cost`, `nova diff`, mocked replay and its counters, `nova query`,
the dashboard (`/api/runs/{id}` returns transport records separately as
`transport_model_calls`), the knowledge graph, and the exporters. Evidence surfaces that
hash, scan or bundle the file read every record. A transport record whose logical record
is missing (the call was cancelled before the SDK hook wrote it) counts once, so a call
is never dropped from a count. The rule lives in one place,
`novafabric.capture.record_roles` (`logical_model_calls`, `is_transport_record`).

**Capsules captured before ADR-0305** carry no marker. Readers recognise the old
duplicate shape: a response-less wire record followed by an SDK record for the same
request (model + messages) that encloses it in time, or, without timestamps, follows it
with only retries in between. Anything less certain is counted, so the fallback never
under-counts. The `model_call_count` sealed into an old `capsule.yaml` is not rewritten:
it keeps the doubled value it was signed with.

Some optional fields matter for the architecture:

| Field | Purpose |
|---|---|
| `evidence_digests` | `{path: {sha256, size_bytes}}` for every file present at the digest step except `capsule.yaml` and `.seal/`. This field is what binds the whole directory to the seal; a file added later (see below) is not in it. |
| `parent_run_id`, `replay_of_run_id`, `replay_mode` | Relationships to other capsules. `replay_of_run_id` becomes a `replayed_from` lineage edge. |
| `session_id`, `sequence` | Membership in a multi-turn session (experimental) |
| `facets`, `extensions` | Additive extension points (`slurm`, `kubernetes`, …) that let the format grow without a new top-level format |
| `exit_code`, `error` | The failure record. A failed run is still a complete capsule. `error.type` is `NonZeroExit` when the workload ran and exited non-zero, `KilledBySignal` when a signal ended it (`WorkloadInterrupted` when `nova capture` itself was interrupted; both have `status: aborted`), `OutcomeUnknown` when a batch job ended and nothing says how (also `aborted`), and `WorkloadNotStarted` when the runner could not start it (`runner_status: failed_setup`, e.g. `command not found: <argv0>` from `runners/_local.py`), so the record never claims that something exited (`WorkloadNotStarted` is new in v0.105.0). |

## The redaction proof: `redaction-proof.json`

The secret scanner runs on every capture. It scans and redacts, in place, the
call and event streams (`capture/secrets.py:SCAN_TARGETS`), `env.lock`,
`assets.jsonl`, `lineage.jsonl` and every file under `inputs/` and `outputs/`
(`ARTIFACT_SCAN_TARGETS`, `ARTIFACT_SCAN_DIRS`). The manifest is redacted before
`capsule.yaml` is written. Binaries are scanned by string extraction, and a binary
that carries a key-shaped match is dropped
([which files count as binary](#text-with-bytes-that-are-not-utf-8)). A final residual pass rescans every
file in the finished capsule before `evidence_digests` is computed, and the final
manifest is checked again before it is sealed. The rule pack is `gitleaks-core-v0`
0.15.11, which matches known key formats, URL passwords and values after a name such as `password=`. Its proof file records:

- the SHA-256 of each scanned file before redaction and as finally written. Where a
  value a person chose was found (such as a URL password), the value recorded for
  "before" is opaque: it is keyed with a key that is never stored, so it cannot be
  compared with a copy of the original file;
- for each finding: the rule ID, byte offset, length, redaction strategy, and the
  SHA-256 of the matched secret (never the secret itself);
- the hash of the rule pack, and a `chain_hash` over the canonical proof;
- `masker_findings[]` and `masker_errors[]` from the pluggable masking pipeline
  (`masking/`);
- `residual_check`: what the final pass rescanned, any residual it redacted, and
  any file whose after-hash it updated because the file changed after its first
  scan;
- a skipped `<path>#tampered` target for each capsule path the workload replaced
  with a link or special file (see
  [After the workload runs](#after-the-workload-runs-the-capsule-is-untrusted-input)).
  The scanner never reads or rewrites such a file: it opens every file without
  following a link or blocking on a FIFO, and rewrites by atomic rename.

`redaction-proof.json` is listed in `evidence_digests`, so a seal covers the proof
along with everything else.

### What the scanner detects, and what it does not

Redaction is **best effort**. The proof records what was scanned and what was redacted.
It is **not** proof that
a capsule contains no secret: detection is by pattern, so a secret in a format or position no
rule knows passes through unchanged and the proof shows zero findings for it. The known
limits are listed below.

**Detected** by `gitleaks-core-v0` 0.15.11 (65 rules, `capture/secrets.py:_RULES`):
API keys with a known prefix for OpenAI, Anthropic, Hugging Face, Replicate,
LangFuse, LangSmith, Weaviate, Qdrant and Pinecone (`pckey_`/`pcsk_`); from pack 0.11.0
Groq (`gsk_`) and Perplexity (`pplx-`) keys with 40 or more letters or digits; from pack 0.13.0
Together project and organization keys (`tgp_v1_`, `tgo_v1_`); Cohere, older
Together and Mistral keys by shape alone (a bare 40-character alphanumeric, 64-hex
or 32-character alphanumeric token), which is also why those three rules never
cause a binary file to be dropped; AWS access key IDs (`AKIA`, `ASIA`, `ABIA`, `ACCA`, `A3T…`); an AWS secret access
key *when its key name is next to it* (`AWS_SECRET_ACCESS_KEY=…`,
`"SecretAccessKey": "…"`; from pack 0.12.4 (works today) after any mix of whitespace (also
escaped, as in a JSON line), quotes and `: = , -`, such as `${AWS_SECRET_ACCESS_KEY:-…}` or `aws_secret_access_key,…`,
and from pack 0.12.5 (works today) also `>`, `|`, a backtick and `*`, as in XML
(`<SecretAccessKey>…`), `=>` and Markdown tables, code spans and bold names; in a binary file
the name and the value may be on two lines); GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`,
`github_pat_`; from pack 0.15.11 (works today) also an installation token written as
`ghs_<app id>_<JSON Web Token>`); from pack 0.15.11 (works today) LangSmith keys that start
`lsv2_pt_`, `lsv2_sk_` or `lsv2_tr_` (older packs know only the `ls__` form); also from pack
0.15.11 (works today) npm (`npm_`), PyPI (`pypi-`), Databricks (`dapi`), SendGrid (`SG.`), Google
OAuth (`GOCSPX-`, `ya29.`), Vault (`hvs.`, `hvb.`), age (`AGE-SECRET-KEY-1`), xAI (`xai-`) and
`sk-None-` keys; a Telegram bot token, in a Bot API URL or, when its secret starts with `AA`, also
on its own; the secret path of a Slack, Discord or Microsoft
Teams webhook URL; the credential of an `Authorization: Basic` header; and the cookies of a
`Cookie` or `Set-Cookie` header when one of them holds 8 characters or more; also from pack
0.15.11 (works today) the cookies given to `curl` with `-b` or `--cookie`, and cookie values held
as data, `cookies={"name": "value"}` or a list of `{"name": …, "value": …}` entries as a browser's
storage state or a HAR file holds them (each value is replaced on its own, from the first one of
8 characters or more); the password given to `curl` (`-u`, `-U`, `--user`, `--proxy-user`),
attached to `-p` of a `mysql` or `mariadb` command, or given to `sshpass -p`, when the command's
name stands within 512 characters before it (for `sshpass`, with only its own options between),
up to the closing quote when it is quoted; the password of a `.pgpass` entry that names port 5432, 5433, 6432 or 6543,
or port `*` after a host that is `*`, `localhost`, or a name or address with a dot; the value of an upper-case `…_PASS`, `…_PWD` or `…SIGNING_KEY` variable and of
`AccountKey=` or `SharedAccessKey=`; the `auth`, `identitytoken` and `registrytoken` of a Docker
configuration when the value is plain base64 of 16 characters or more; and an npmrc `_auth` or `_authToken`; NovaFabric's own API keys and webhook secrets; the password in a
`scheme://user:password@host` URL (only the password is replaced, and the proof's
`match_hash` for it is keyed, so it is not a plain SHA-256 of the password), and from pack
0.12.1 (works today) a PostgreSQL, MySQL or MariaDB URL password that holds an unencoded
`/`, `?` or `#`, from pack 0.13.1 (works today) one in any URL but an `http(s)`, `ws(s)` or
`ssh` one (`redis://`, `mongodb://`, `amqp://`, `nats://`, …), and from pack 0.13.2 (works today)
one that starts like a port (`redis://:123/…@host`) and one in an `http(s)` or `ws(s)` URL, where
the text after the `@` shows a login; from
pack 0.10.0 a token alone in an `http(s)` URL (`https://<token>@host`: 20 or more letters,
digits, `_` or `-`, with a letter and a digit, so `git@` and `ssh://` user names stay); from
pack 0.9.0 the body of a PEM private key (also when each line carries a short prefix: a line
number as `cat -n` or `grep -n` print it, a file name as `grep -H` prints it, the `-` or `+`
of a diff, `>` quoting, a `#`, `//`, `*` or `;` comment mark, a `|`, or a numeric date or time
such as `2026-01-31T10:11:12Z`; from pack 0.15.9, in a key that is cut off, a line after the first is
read as part of the key only where no value can follow on it or where it starts with 40 base64
characters or more, so that a password, a JSON Web Token or a prefixed token printed after the key is
masked too), JSON Web Tokens, `Bearer` tokens (any run of
8 or more after an `Authorization` name; elsewhere 16 or more with a digit), Slack
tokens, Google API keys (`AIza…`), GitLab tokens (`glpat-` and the other `gl…-`
prefixes), Stripe live keys (`sk_live_`, `rk_live_`), the value of an
`access_token` URL query or fragment parameter, and from pack 0.12.0 the value of the other
[credential query parameters](../faq.md#what-does-the-secret-scan-not-catch) (`?api-key=`,
`&client_secret=` and so on, rule `url-credential`; 8 characters or more, and `code` 16 or
more), in any text such as an exception message, and from pack 0.12.2 (works today) the value
of a nested one by its innermost name (`?user[password]=`, `user%5Bpassword%5D=`), and from
pack 0.12.3 (works today) more names, such as `passwd`, `password_confirmation`,
`session_token`, `secret_key` and `x-goog-credential`; from pack 0.14.0 (works today) `auth`, and a name with an
index (`?key[]=`), percent-encoded letters (`?k%65y=`) or a `;` before it (`?a=1;key=`), and a value directly after
a name (rule `named-secret-value`, below); from pack 0.14.1 (works today) an AWS key ID, a GitHub, Slack,
Google, GitLab or Stripe key and a JSON Web Token directly after a percent escape, encoded up to three times
(`%2FAKIA…`, `%252F…`), or after `\xNN`; from pack 0.15.1 (works today) such a key and a `Bearer` token directly
after any other escape of a Python, C, JSON or shell string (`\0`, `\012`, `\v`, `\U0001f511`) or after a colour
code written as one (`\033[0m`), and in `Bearer x2_password="…"` the value and not the
name; from pack 0.15.0 (works today) a credential parameter and a password in a URL that is itself
percent-encoded, up to three times (rules `encoded-url-credential` and
`encoded-url-password`: `?next=%2Fcb%26token%3D…`, `postgresql%3A%2F%2Fuser%3A…%40host`), with the same names and
lengths as in a plain URL, also when only a part of the punctuation is encoded (`?token[]%3D…`,
`https://user:…%40host`, `https%3A%2F%2Fuser%3A…@host`). Colour,
cursor and title sequences next to or inside a token are read through, except in the forms
listed under "Not detected".

**A value after a name** (works today, rule `named-secret-value`). In plain text the value directly after
`password`, `passwd`, `passphrase`, `secret`, `token`, `api_key`, `access_key` or `secret_key` is masked
whatever its shape: `api_key=…`, `API_KEY: …`, `client_secret="…"`, `host=… password=…`. The name may be the
end of a longer one (`DB_PASSWORD`) and in any letter case. The value needs 8 characters or more, with a digit
and a letter among the first 64. It is read up to a space, a quote, a backslash or one of `, ; & $ ( ) [ ] { } < > |`,
so the rest of a password that holds one of these is kept, and all of it when only letters, digits, `_` and `.` come
before a `(`, `[` or `{`, which reads as code. When another rule knows the value, that rule names
it; if the value goes on after the known key (`password=<key>!rest`, `?token=<key>/rest`), the manifest and the digests
of arguments hide all of it, and so does a text line from pack 0.15.3 (works today) when the rest has four letters or
digits in a row; a shorter rest, and one that starts with `@` as a host does, stays in a text line. Kept, because they are usually no secret: `token=None`, `max_tokens: 100`, a call or an attribute
(`token=make_token2(x)`), a URL or a path, a digest (`sha256:…`), a reference (`vault:…`, `env:…`), a
placeholder (`your-…`, `xxxx…`, `${VAR}`, `<token>`), and a Helm `existingSecret`. Something else in this form is masked
although it is no secret, such as the name of a Kubernetes object in `secret=web-tls-1`; a replay then
[cannot tell two such values apart](replay-modes.md#masked-values). A value in quotes is also found in JSON text
that is itself a JSON string, at any depth. From pack 0.15.2 (works today) a value after `=>`, `->`, `:=` or `==` is
masked as well, also when the name is quoted or in brackets: `:password => "…"`, `'api_key' => '…'`, `token := "…"`,
`[password] => …`, and `["password"]=> string(15) "…"` as PHP dumps it, with the value on the same or the next line. Kept
there are a member (`token->value1`), a version (`tiktoken==0.12.0rc1`) and lower-case words joined by `_` or `.`
without quotes. A recorded command
argument such as `API_KEY=…` is masked too, and a replay that would re-run that command is refused.

From pack 0.15.3 (works today) a `Bearer` token is masked with its parts of 4 characters or more after a `:`
(`Bearer <key id>:<secret>`).

From pack 0.15.4 (works today) two more forms are masked. A value joined to its name by `_`, as a flattened key
name writes it, when it starts with 16 or more hex digits and goes on after `-` or `:` with four letters or digits
in a row (`password_<hex>-<secret>`); without that rest the hex run is treated as before. And the AWS secret access
key of a pair that names it: `{"name": "AWS_SECRET_ACCESS_KEY", "value": "…"}`, also as YAML `name:` / `value:`, with
the name first and nothing but punctuation and spaces between the two fields.

From pack 0.15.10 (works today) a value after a name, and the value under a quoted password, credential or API key
name, is read after up to 64 spaces or tabs on each side of the separator, as a config that aligns its columns writes
it (`password:        …`, `password        = …`; a tab also as `\t` in a stored JSON line). Earlier packs stopped
after 4. A value on the line after its name is not read.

**A password field** (from pack 0.15.4, works today, rule `password-field`). The value under a quoted key that ends in
`password`, `passwd` or `passphrase` is masked, in JSON text, in JSON inside a string and in a Python dictionary:
`{"password": "…"}`, `"db_password": "…"`. The value needs 8 characters or more, with a letter and a digit, and no
space, quote or backslash; a URL, a path, a digest, a reference and a placeholder are kept, as after a name.

**A password the manifest holds in another shape** (works today, in `capsule.yaml` only, rule
`password-field`). The sealer also reads the manifest by its structure. Under a key that ends in `password`,
`passwd` or `passphrase`, or in the plural of one, it masks a value in a list and one under a `value` field. It
masks the `value` beside a `name` or `key` that ends so (`{"name": "DB_PASSWORD", "value": "…"}`), and a value
that starts with a space, a quote, a backtick or `{`. What is left without those first characters has to be
masked as `password: …` would be. Other field names below a password key (`{"password": {"current": "…"}}`) are
not read.

**Characters past ASCII** (from pack 0.15.5, works today). A value after a name, and one under a password key, goes
on over a letter or sign that is not ASCII (`é`, `中`), as it stands or written as `\uXXXX` in JSON, also in JSON
inside a string. So does a character of the value that a writer escapes, such as `\u002b` for `+`, and under a
password key any other, such as `\u0026` for `&`. After a name, `\u0026` ends the value, as `&` does. An escape of
a space or a quote ends it too. Text that follows a value with no space between, in a script that writes none, is
masked with it.

`\/`, as PHP writes every `/`, is read as `/`: in a value, in a URL (its password, token or parameter) and in a
`Bearer` token. A path or a URL written that way is kept, as when it is written plainly.

**Masked although it is no password:** when a URL can be read both ways, the `url-password`
rule masks. This happens when the text after `host:` holds an `@` further on and is not only a
port number or a placeholder of one, as in `http://api:v1/users/a@b.example/x`, and for a real
port in other URLs when a login could follow, as in `amqp://mq:5672/vhost@prod/`. The host
stays readable. The text directly before an `@`, up to the colon, is always masked, also when
it is a placeholder (`https://user:$PASSWORD@host`).

**Credential keys and split `Bearer` tokens** (from pack 0.15.6, works today). The rule `credential-field` reads, as
`password-field` does, the value under a quoted key that ends in an access, refresh, ID, auth, session, bearer or API
token or in a client, app or consumer secret: `{"accessToken": "…"}`, `"client_secret": "…"`. A bare `token`,
`secret` or `api_key`, names such as `tokenId` or `maxTokens`, and a `${NAME}` reference are not read. The rule `split-bearer-token` masks
a `Bearer` token with an apostrophe inside it (`Bearer ab'…`, `ab''…`) when what follows the apostrophe has 8
characters or more and a digit.

**API key fields** (from pack 0.15.8, works today, rule `api-key-field`). The value under a quoted key that ends in
`api_key`, `apiKey` or `api-key` is masked, in the forms a password field is read in, and also when the line ends
after it: `{"api_key": "…"}`, `'x-api-key': '…'`, `"apiKey": "…"`. The value needs what a password needs. A value
that starts as a reference or a placeholder (`${…}`, `$(…)`, `$NAME`, `{{…}}`, `<…>`, `%NAME%`, `os.environ/…`) and
one written as an environment variable name (`OPENAI_API_KEY_2`) are kept. A value under `secret` or `token` alone
is still not read, since a document often holds a name, a count or a position in a list there.

**Split `sk-` keys** (from pack 0.15.7, works today). The rule `split-api-key` masks an `sk-` key that holds an
apostrophe (`sk-ab'…`, `sk-ab''…`, also written `'\''` or `'"'"'`), wherever in the key it stands, when what
follows has 8 characters or more and a digit.

**In the manifest and the recorded command** (works today). Under a key, or beside a `value`, whose name ends in a
secret's name (`API_TOKEN`, `client_secret`), a list, an object or a `{name, value}` pair is masked like the value
written after that name. Every string inside such a list or object is masked, also one that is no secret, such
as the name of a Kubernetes object in `secret.secretName` or a time in `token.expires_at`. Also (works today, not in
v0.129.0 or earlier) a pair is also read when its name is an environment variable as above (`…_PASS`, `…_PWD`, `…SIGNING_KEY`,
`AccountKey`) or ends in `Cookie`, and so is a list of two (`["password", "…"]`). What is kept after that name in
text is kept here too; in a list of two, a value that repeats the name is kept, so is one that reads as an
identifier (`sha256sum1`, `kubernetes.io/tls-v1`), also when it is a password, and unless the name is a cookie
header the value needs 8 characters or more with a letter and a digit. In a shell command line (`sh -c`) a secret flag is also read right after a written `\n`,
`\r` or `\t`.

**Not detected** by the default pack (checked against pack 0.15.8):

- a value after a name that starts with a short word, a quote or `;` inside its quotes, or an apostrophe
  (`password=ab …`, `password=";…"`, `token=ab'…`), and a key without a known prefix pattern that a line break or
  an apostrophe splits;
- an `sk-` key that a line break splits, or that an apostrophe splits when what follows has fewer than 8 characters
  or no digit; a key with another prefix (`ghp_`, `hf_`, `AKIA`, …) split by an apostrophe;
- a `Bearer` token split by an escaped apostrophe (`Bearer ab\'…`, `ab'\''…`);
- `Authorization` schemes other than `Bearer` and `Basic`, a `Basic` credential made of lower-case
  letters only, and a cookie header whose values are all shorter than 8 characters (before pack
  0.15.11: any `Cookie` header and any `Basic` credential);
- a password given to a tool other than `curl`, `mysql`, `mariadb` and `sshpass` (`psql`,
  `wget --password x`, …): `-p` and `-u` mean other things to most tools, so no general rule is
  safe; a `curl` or `mysql` password of digits only (it reads as a `uid:gid` or a port), any of
  these passwords of fewer than 3 characters, and one given as separate list items
  (`["curl", "-u", "user:pass"]` as a structure, not as text), or one that follows a `|` on the same
  command line, for `mysql` and `mariadb` also a `;` or `&`, even inside quotes; of a quoted password
  that holds a backslash or is longer than 256 characters, only the first word is read;
- cookies written another way (`session.cookies.set("name", value)`, pairs in a list of tuples, a
  YAML block, or a structure inside the manifest, which is read one string at a time), a
  `curl -b` argument that does not start with `name=` (it names a file), and `cookie name=value` in
  running text, where the word is read as a header only with `:` or `=` after it, written `Cookie`,
  or after `-` or `_`;
- a `Cookie` header that does not start with `name=`, or where an empty part, a value with a space
  or a quote outside `{…}`, `[…]` or `<…>`, or more than 64 parts stand before the first value of
  8 characters or more; a value that itself starts with `{`, `[`, `<` or `$` is read as a template
  and does not count, nor does that of `Domain`, `Path`, `Expires` or `Max-Age`;
- a `.pgpass` entry that names another port, or port `*` after a host name without a dot: five
  fields with colons are too common a shape (an AWS ARN with `*` fields is one);
- a `…_PASS`, `…_PWD` or `…SIGNING_KEY` value that is lower-case letters only, digits only, shorter
  than 6 characters, a path, a variable or a call, and such a name in lower or mixed case
  (`db_pass = …` is mostly code); a quoted value that holds a space is read whole, unless it starts
  like a variable, a template, a path or an operator;
- a flag and its value in running text (`--token …`): flags are read in the recorded command of a run only;
- a Cohere, Together or Mistral key, known by its shape alone, directly after a percent escape
  (`%2F<key>`). Encoded URLs hold many ids and digests of the same shape there, so the rule is not applied; a
  64-hex value is still masked after an escape that ends in a capital letter (`%2F`), also when it is a digest
  (`sha256%3A…`);
- most keys directly after a quoted-printable escape (`=3DAKIA…`), as an e-mail body holds it;
- in percent-encoded text: a `Bearer` token (`Bearer%20…`), a value after a name that is no URL parameter
  (`password%3A%20…`), a parameter whose name is itself partly encoded or that follows a `;`, a token alone as the user
  name of a URL (`https%3A%2F%2F<token>%40host`), and a URL password that held an unencoded `/`, `?` or `#` before the
  URL was encoded;
- a URL password where only a part of the URL's start is encoded, as common encoders do not write it: a plain `://`
  with an encoded colon in the login, `https://user%3A<password>@host` (also with `%40`), or a plain first colon with
  encoded slashes, `https:%2F%2Fuser:<password>@host` (or fully encoded after it);
- a bare 40-character AWS secret access key with no key name next to it (one
  made only of letters and digits may still be caught, by accident, by the
  Cohere shape rule; one containing `/` or `+` is not);
- under a password key in JSON, a value that has only letters or only digits, is shorter than 8 characters, or
  holds a space, a quote or a backslash, and a number;
- a value in a `name` / `value` pair (`{"name": "DB_PASSWORD", "value": "…"}`), unless the name is that of an
  AWS secret access key and comes first, or the pair is in `capsule.yaml` (see the password shapes above);
- from pack 0.15.9, a line of a private key, after the first, that is shorter than 40 characters and has other text behind it
  on the same line, such as a note; and one of 40 or more that runs straight into `.`, `_` or `-` and a
  letter or digit. The rest of that key, every later line, is then left too. The other way round, a name of 40 or more unbroken letters and digits directly after a
  cut-off key is still read as part of it, and the value behind it is left;
- a legacy Pinecone key that is a bare UUID (indistinguishable from a run ID);
- a 32-character Mistral-shaped token that reads as an exception class name: letters
  only, in CamelCase words, ending in `Error`, `Exception` or `Warning`;
- a `Bearer` token without a digit, or shorter than 16 characters, with no
  `Authorization` name before it;
- a PEM private key on several lines of a file that is scanned as binary, when it is cut off
  with fewer than 300 base64 characters left, or has no line of 40. A binary file that holds a
  whole key is dropped (from pack 0.12.5, works today); one that only names the `BEGIN` and `END`
  lines, as a crypto library does, is kept;
- a PEM private key whose lines carry any other prefix, such as a log level, a host or
  process name, a month name, a context line of `grep -C` (`key.pem-3-…`) or a file name
  with spaces;
- a value after a name and more than 64 spaces or tabs, or on the next line (`password:` then the value), and one
  after an `=` without quotes that has a space behind it and none before it (`password= …`);
- a value written right after its name with no `=`, `:` or space (`passwordX`, `password_<id>-X`);
- a value after a name (`password=…`) that is shorter than 8 characters, has only letters or only digits, or
  starts with any other character than a letter, a digit or one of `_ + / ~ ! @ # % ^ * -`; one after
  ` = ` without quotes that reads as code (lower-case words joined by `_` or `.`); one after a quoted name,
  as in JSON (`"secret": "…"`), except before an arrow, `:=` or `==` and under a password, credential or API
  key name (rules `password-field`, `credential-field` and `api-key-field`, above); one after another arrow (`password → …`, `~>`,
  `-->`), after `->` without quotes and without a space beside it, or after the name of a PHP property with its
  visibility (`["password":protected]=>`, `[password:protected] => …`); one after a name of a place
  in a list (`next_token`, `page_token`, `continuation_token`); and one after any other name (`db_pass=…`, `pwd=…`);
- a value after a name in brackets with a plain `=` (`[password] = …`), or after a colon with a space before it and no
  quotes (`password : …`);
- a value after a name when that name follows the value of another name with nothing between the two
  (`token := …password: "…"`): the name can be masked as the end of the first value. After an arrow, `:=` or `==`
  only about the first 120 characters of a value are searched for a next name, after `=` or `:` none are;
- the rest of a value after a name when it is split: over two chunks of a streamed answer, two events or two
  lines, each part is read alone, so the part that follows the name is masked only when it is long enough by
  itself, and the part without the name is kept;
- any other password outside a URL, and a user name given as the only credential
  (`https://token@host`); also a nested name with plain brackets and no `?`, `&` or `#`
  before it (`user[password]=…`), which reads as an assignment in code;
- a nested `key` or `code` parameter (`filter[key]=…`), which usually holds a plain name;
- a URL password that contains an unencoded space, quote `"`, backslash, `<` or `>`, or,
  in an `ssh` URL (`git+ssh://` too), an unencoded `/`, `?` or `#`;
- a URL password that holds an unencoded `/`, `?` or `#` and reads as a path:
  - it starts like a port (1 to 5 digits up to 65535, then `/`, `?`, `#` or `,`) after a user
    name, only a bare host name follows the `@` (no port, path or query), and the password has
    no digit before a letter and none of `+ = ! % * ~`;
  - it starts with a port number in a web URL (`http(s)`, `ws(s)`, `git+https`), as in
    `https://host:8443/users/a@b.example/x`, or with what stands for one: a word that ends in `port`, with or
    without a number (`PORT1`), `http`, `https`, `x…`, `n…` or `p`, or a template (`{port}`,
    `{{port}}`, `${PORT}`, `$(PORT)`, `$PORT`, `%(port)s`, `%d`);
  - it starts with a template that names a port (`$PORT`, `${MQ_PORT:-5672}`, `{{port}}`,
    `$(PORT)`, `%(port)s`) after a user name, in any other URL;
  - only a bare host name in a web URL follows the `@`, under the same condition on its characters;
  - it has only letters in an object-store, registry or gRPC URL (`s3://`, `gs://`, `docker://`,
    `oci://`, `grpc://`) and no port follows the host, or a version or digest follows the `@`
    there, as in `docker://registry:latest/img@v1`;
- in any URL, a password with a `/`, `?` or `#` when it holds `?name=` or `://`, or when it holds a
  quote `'` followed by punctuation such as `,`, `.` or `)`; and one that holds `@` before
  its first `/` and a quote, `,`, `;`, `:`, `|` or bracket after it (only the part before
  that `@` is masked);
- Stripe test keys, Google Cloud keys that are not `AIza…` API keys, Azure keys, and
  any other provider whose prefix is not in the list above;
- a credential that a terminal control sequence splits, in a form the scanner does not
  read (the forms it does read are listed in the module docstring of
  `capture/_control_sequences.py`): `\33[` and `^[[` (as `cat -v` writes it), `\b` and
  `\u0008`, a carriage return, a zero-width character, an 8-bit control byte other than the
  CSI and the OSC introducer, an OSC or DCS string whose body holds a tab, another control
  byte, a backslash or more than 4096 characters, a CSI with more than 64 parameter
  characters, colour added as markup, and backspace overstrike; for the Cohere, Together
  and Mistral shape rules also a cursor movement inside the token. A stray `ESC` directly
  before a key can take the key's first letter;
- an AWS secret access key whose key name is followed only by control sequences, with no
  `=`, `:`, whitespace or carriage return between the name and the value (a colour, a
  cursor movement or a backspace, or nothing at all): it is not read as a key and its
  value;
- an AWS secret access key joined to its key name by hyphens only
  (`aws-secret-access-key-…`), which reads as one identifier;
- an AWS secret access key with any other character between the name and the value, such as a
  parenthesis, a word, an XML attribute or `CDATA` marker, or an HTML entity (`&gt;`, `&quot;`);
- generic high-entropy strings (there is no entropy rule);
- personal data such as email addresses, names or phone numbers. The opt-in
  `novafabric-email` masker (ADR-0135, experimental) masks email addresses when
  you configure it; nothing masks other personal data by default.

**Text that is cut short** (works today, since v0.124.0; v0.122.0 and earlier cut first). A capsule
keeps only the start of a retrieved document (4096 characters, `record.wrap_retriever`) and of
a Google ADK or OpenAI Agents run error (500 characters). A text that has to be cut is redacted
before the cut, so that a secret at the boundary is not left in a shape no rule matches; the
redaction proof has no finding for that text. The same applies to a name in an imported OTLP
trace that is longer than 256 characters (experimental).

Treat a capsule as **secret-scanned**, not as secret-free. If your workload can
print credentials in a format above, add a masker for it or keep it out of the
captured output.

**Argument vectors.** The `command` (and any `argv`) recorded in `capsule.yaml`,
the capture span in `trace.jsonl` and the OpenLineage events has the value after a
`--password`, `--passwd`, `--passphrase`, `--token`, `--secret`, `--api-key` or `--access-key` style
flag (also `--flag=value`, and inside the string of `sh -c`) recorded as
`[REDACTED:secret-flag-value]`. So is the password of `curl -u user:password` (also `-U`, `--user`,
`--proxy-user`), of `mysql -ppassword` (also the other MySQL and MariaDB clients) and of
`sshpass -p`, and the cookies of `curl -b` or `--cookie`, when the
program is an earlier argument, named alone, in a `bin` directory or as a `.exe` file *(experimental)*. The workload
still receives the real value; a replay
that would re-run a recorded command holding the marker is refused
(`error.guard: argv_redacted`). Other short flags, such as `-p` of another program, and a secret
passed as a bare positional argument, are not recognised.

An option that names a tokenizer's marker or a count is not a secret, although it ends in `token`:
`--eos-token`, `--max-token`, `--forced_bos_token`, `--image-start-token`. For that, every word before
`token` has to be one that model libraries use there, and at least one of them a marker (`bos`, `eos`,
`pad`, `unk`, `sep`, `cls`, `mask`, `start`, `stop`, `end`) or a count (`max`, `min`, `num`). With any other
word (`--front-end-token`, `--acme-eos-token`), or no marker at all (`--image-token`), the value is masked.

*Experimental.* An argument that is itself a JSON object or list, or a flag with one as its value
(`agent '{"password": "x"}'`, `agent --config='{"password": "x"}'`), has the value of every key of such a name masked the same way, at any
depth: `{"password": "[REDACTED:secret-flag-value]"}`. A list or object under such a key is masked as
one value; `true`, `false`, `null` and empty values stay. The rest of the argument stays as typed. An
argument over 1,048,576 characters, nested more than 512 levels deep or with a number too long to read
is masked whole (after `--config=`, only what follows the `=`). So is one that starts like JSON and
names such a key but is not valid JSON: a trailing comma, single quotes, `=>` for the colon, two
documents, text after the end. White space (also a no-break or zero-width space) or a byte order mark
before the JSON, and a line break inside a string, are allowed. **Not seen as almost JSON,** so kept as
typed: `{password=x}`, a pair such as `('password', 'x')`, a name in back quotes or triple quotes, a comment
between the name and the value, and a name with an octal or `\U` escape. **Not read as JSON:** `config={...}` with no dash before the name, JSON inside a JSON string, and the
command's output. The cost grows with the size of the argument: for 128 KiB, the longest
argument Linux passes to a program, 0.3 s of CPU time if it is filled with nothing but such keys and 0.04 s with
none; inside an `sh -c` string, up to 0.6 s and 0.13 s (one laptop, 2026-12).

*Experimental.* When a Slurm, PBS, LSF or Kubernetes client refuses a job, its message is recorded
without the values masked above, also where it shows one alone or shows the JSON with other spacing.
A value is found as typed, quoted for a shell, in YAML or Python, and as JSON, also inside another JSON
string and with `&`, `<` and `>` as `\u0026`, `\u003c` and `\u003e`, which is how `kubectl` prints them. It is
not found percent-encoded, in base64 or broken over two lines.
A value under 4 characters, or `true`, `false`, `null` or `none`, is masked there only after a secret
name or, from a JSON argument, as a whole string or number, because replacing it everywhere would make
the message unreadable. A value of only letters or only digits that is shorter than 8 characters is
kept inside a longer word or number (`queue` in `queues`, but also `hunter` in `-phunter`). With more than 1,000 such values the whole message is masked.

Inside an `sh -c` string the value is the whole shell word, quoted, escaped and substituted
parts included (`--password=abc'def'`, `` --password `cmd` ``), and the flag is read without
its quoting (`"--password" X`, `"--password=a b"`). A value made only of plain `$VAR` or
`${VAR}` references is kept, since the line holds no secret. A default (`${VAR:-x}`), a
command substitution (`$(cat file)`) and literal text (`'$abc'`) are masked.

*Experimental.* A shell word that is JSON is read as an argument is, with its quoting undone:
`sh -c "agent --conf '{\"password\": \"x\"}'"` and `CONF='{"password": "x"}' agent` keep all but the value.
A value made only of plain `$VAR` references is kept here too. JSON is also found in a `$(...)`, in backticks
and in a quoted command line (`ssh host "agent '{...}'"`), up to four levels; what goes deeper and seems to
name a secret is masked whole. So is a word whose quoting would not fit around the marker, and an
`sh -c` string that itself starts with `{` or `[` and names such a key. **Not read:** JSON with spaces that no quotes
hold together, which includes a here-document and a dictionary in `python -c` code, and JSON right after a short
option (`curl -d'{...}'`, with no space).

This masking is best effort: it is not a shell parser. A command line nested inside further
quoting (a second level of `sh -c`, a here-document) may be masked more or less than the
shell would read it. A flag name built by a variable or ANSI-C escapes, split by a line
continuation, or a value given as `<(…)` or through `eval`, is not recognised.

Whether a flag takes a value cannot be read from an argument vector. A flag that starts
`--show-`, `--print-`, `--ask-` or `--prompt-` is taken as a switch, so the next argument
is kept (`--show-token script.py`; `--show-token=value` is still masked). After any other
switch with a secret-like name, the next argument is masked although it is not a secret,
and the capsule then cannot be re-run.

### Text with bytes that are not UTF-8

(Works today.) A file under `inputs/` or `outputs/`, or another scanned file, that holds a NUL or a byte that is not
UTF-8 is read as a binary: only the rules for key formats read it, and a match drops it. When none of them matches,
the rules that go by a name (`named-secret-value`, `password-field`, `credential-field`, `api-key-field`) also read
it and mask in place, but only when all of these show that it is text:

- its name ends in `.txt` (the captured stdout and stderr), `.log`, `.env`, `.json`, `.jsonl`, `.yaml`, `.yml`,
  `.ini`, `.cfg`, `.conf`, `.toml`, `.csv` or `.md`;
- it does not start with a known binary signature (archives such as tar and zip, images, SQLite, Parquet, PDF,
  NumPy, pickle, programs);
- it holds no two NUL bytes in a row (single NULs, as `env -0` writes, are fine);
- it holds no control byte other than tab, line and page breaks, BEL, backspace and ESC.

Only the value is replaced (in a JSON or YAML file of up to 8 MiB, quotes can be added around the marker). A byte
that is not UTF-8 and lies in `0xC0`-`0xFF`, the letters of Latin-1, can be part of a value; any other such byte ends
it, and what follows stays. The rules that know a key only by its length (Cohere, Together, Mistral) do not read
such a file.

Limits. A value that only its name marks as a secret stays as written in:

- a file with any other name, or one that fails a condition above, such as UTF-16 text, output in which a binary
  dump follows the text, or output with other control bytes;
- a value that such an ending byte cuts to fewer than 8 characters (the rest of a longer one stays after the
  marker), and a quoted `password`, `accessToken` or `api_key` field with such a byte inside its quotes.

Data with no header, no two NULs in a row and no such control byte, written to stdout or to a file with one of the
names above, counts as text: if it holds a name with a value, the value is replaced, and a length or checksum in
that data no longer fits.

### Size limits

**Works today.** For a text that holds control sequences, what a scan keeps in memory and
the work it does at one time do not grow with the size of the text. A text of up to
128 000 characters is scanned as a whole. A longer one is scanned in pieces of at most
1 Mi characters, each cut after whitespace and moved on past any match that starts before
the cut (a key name stays with its value, a token with the control sequences inside it).
A piece holds at most 64 000 control sequences. Only a run of characters without
whitespace can be too dense to cut: more than 128 000 control sequences, or any control
sequence in a run over 4 Mi characters. Such a run is **not scanned and is not kept**: it
is replaced whole by `[REDACTED:scan-limit]` (with the `hash` strategy
`[REDACTED:scan-limit:sha256:…]`, the digest being of its length, with `drop` nothing),
the whitespace around it stays, and the redaction proof carries a finding with the rule id
`scan-limit`. Nothing past a limit is passed on unscanned.

The same holds for an AWS secret access key name followed by more than 4096 characters
that can only be the gap (whitespace, quotes, `: = , - > | *`, a backtick, control
sequences, which count as one each): what follows the name, the gap and the word after it, is replaced by the
same marker, so a long gap does not keep the value in clear. The name may itself be split
by control sequences. The refused word ends before another key name, so a second name
and its value are read as usual, and the word that is replaced may be longer than the
value (a harmless over-redaction). Up to 4096, the value is matched as usual.

What is not bounded by these limits:

- a run of non-whitespace without any control sequence (a base64 line, a minified JSON
  document) is not cut, whatever its length: it is scanned whole, and what the scan holds
  grows with the run (about one more copy of it) and its time with its length;
- the text of the result is built in memory, so a changed text of N characters costs about
  N more while it is built;
- in a JSON or JSONL file scanned as text, the replaced run reaches to the nearest
  whitespace on each side, so a line that holds one no longer parses. A structure scanned
  string by string (`redact_json_strings`, the event payloads) replaces only the string.

Coloured output with ordinary whitespace stays far below the limits; a long single line
made of control sequences does not. An artifact over 64 MiB is read in windows, as before.

## Capsules written inside a framework call

**Works today** (the streaming behaviour, the measured `host` block, the replay
refusal and the shared finalization described here shipped in v0.105.0). The framework
adapters (`src/novafabric/adapters/*.py`; LlamaIndex, Pydantic AI, Haystack,
smolagents, Bedrock AgentCore and, through `adapters/_entry_points.py`, CrewAI,
AutoGen and DSPy share `adapters/_capsule.py:AdapterCapture`; LangGraph, OpenAI
Agents, Google ADK and A2A write their own manifest) and the
`@agent` decorator (`novafabric.sdk.agent`, in `sdk/agent.py`) write a capsule from inside the
Python process:

- `capture_mode: sdk-decorator`, and `command` is a label such as
  `@langgraph:demo`, not a program. `nova replay --mode mocked` refuses such a
  capsule up front (see [Replay modes](replay-modes.md#which-capsules-each-mode-accepts)).
- `host` comes from `host_info()` and `model_call_count` counts logical calls, as
  above.
- A streamed run in the LangGraph, LlamaIndex or Pydantic AI adapter is captured
  until the stream ends (`adapters/_streaming.py`). One the caller closed early, dropped unread or
  cancelled is `status: partial` with `metadata.partial_reason` (`abandoned` or
  `cancelled`); one that raised mid-stream is `failure`, and the exception still
  propagates. In these adapters and Haystack, a wrapped call made from inside a run
  the same adapter is already capturing records into the open capsule instead of
  opening a second one.
- Finalization is the same as for `nova capture` (since v0.105.0): every
  writer calls `capture/finalize.py:finalize_in_process_capsule` after writing
  `env.lock` and `replay.yaml`. The secret scanner runs over the streams, `env.lock`
  and `inputs/`/`outputs/`; the manifest is redacted before it is written;
  `lineage.jsonl` is written and indexed; the residual pass rescans every file
  (including `replay.yaml` and anything written late); `redaction-proof.json` is
  written once; `evidence_digests` binds every file; the final manifest is gated;
  and the capsule is **sealed when a signing profile exists** (opt-in, as for
  `nova capture`), so `nova verify` checks it the same way. Configured maskers
  (ADR-0135) do not run here.
- Finalization never fails the wrapped call. If it raises, if the manifest gate
  finds a secret, or if a configured seal fails, the capsule is left unsealed (any
  partial `.seal/` is removed), the reason is written to
  `metadata.finalization_error` (redacted), and a warning is logged; the call's
  own result or exception is unchanged. One case writes no `capsule.yaml` at all:
  when the main secret scan itself does not complete (since v0.124.0; v0.122.0 and
  earlier releases wrote one). The streams may then be raw, so the capsule reads as
  unfinished, commands refuse it, and `nova doctor --recover` redacts it.
- The steps *before* finalization are fail-open too (`capture/teardown.py`). If writing the root span, `env.lock` or `replay.yaml`, counting
  the streams, or reading host or package metadata fails, that step is logged and
  counted as a capture failure, the capsule is still finalized (so the secret scan
  always runs), and it is **not sealed**:
  `metadata.finalization_error` reads `capture incomplete: <step>: <error type>`,
  e.g. `capture incomplete: env.lock: OSError`. Releases up to v0.107.0 let the exception
  escape the wrapped call's `finally:`, replacing its result or exception.
- Opening the capsule is fail-open as well. Every framework adapter and the shared
  adapter core open it through `capture.teardown.open_capsule_writer`: if the capsule
  store cannot be created or the capsule directory cannot be opened (a read-only or
  full disk, a file where the store should be), the failure is logged and counted, no
  capsule is written, and the framework call runs **uncaptured** — as `@agent` already
  did. Releases up to v0.107.0 raised that `OSError` from the user's own `kickoff()`,
  `forward()` or `run()` in the CrewAI, AutoGen, DSPy, LangGraph, OpenAI Agents and
  Bedrock AgentCore adapters and in the Haystack, LlamaIndex and Pydantic AI ones, so
  the call never ran. Strict mode's `ConcurrentCaptureRefused` still refuses, as before.

OTLP-ingested capsules (`capture_mode: otel-import`, `metadata.capture_level:
ingested-otlp`, written by `otel/genai_ingest.py` for `POST /api/otlp/v1/traces`)
finalize through the same `finalize_in_process_capsule` call (since
v0.105.0): main scan, manifest redaction (an agent name from a span lands in the
manifest), residual pass, `evidence_digests`, gate, and a seal when a signing profile
exists. A failure keeps every ingested record and leaves the capsule unsealed with
`metadata.finalization_error`. The `ingested-otlp` label is permanent; a seal does not
upgrade it. See [OTLP ingest](otlp-ingest.md).

## Parent and child capsules (prototype)

Distributed runs, such as a SLURM job across several nodes, use a separate
writer, `capsule/writer.py:CapsuleWriter` with `ParentCapsuleTracker`. It records
one PARENT plus N WORKER capsules under a shared `global_run_id`, in a
`capsule.json` that follows `schemas/parent_child_capsule_v1.schema.json`.
`capsule/orphan.py` handles workers whose parent never finalised. It uses a run id
from a manifest as a spool directory name only when it is a ULID or UUID v7, and
its timeout scan skips, with a warning, a child whose manifest or named parent is
unusable. The commands
are `nova run new-run-id | validate-distributed | show | lineage`
(`capsule/cli.py`).

Only this writer records `NOVAFABRIC_GLOBAL_RUN_ID`, `NOVAFABRIC_PARENT_RUN_ID`,
`NOVAFABRIC_RANK` and `NOVAFABRIC_WORLD_SIZE`, and your program has to call it. `nova capture`
writes none of them to `capsule.yaml`: started once for each rank, it leaves ordinary capsules
that share the SLURM job id and do not say which rank they are.

> Two classes named `CapsuleWriter` exist: `capture/capsule.py` writes ordinary
> run capsules, and `capsule/writer.py` writes the distributed parent/child
> layout.

## Read next

- [Sealing and verification](sealing-and-verification.md): how `evidence_digests`
  becomes a signature.
- [Concepts › Run Capsule](../concepts.md#run-capsule)
