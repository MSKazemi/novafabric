# Replay modes

[Architecture, as built](README.md) › Replay modes

> Verified against code on 2026-11-27.

`nova replay <capsule|run-id> --mode <mode>` (`cli/replay.py:replay_cmd`) loads a
capsule and passes it to `replay/_engine.py:ReplayEngine.run`. `--mode` takes five
values, in two groups:

- **Replay modes** — `mocked` (default) and `intervention` (experimental) run the
  captured command again.
- **Capsule checks** — `forensic`, `exact` and `semantic` read the capsule and
  execute nothing. They are not replays of the run: `forensic` inspects it,
  `exact` reports whether it meets the preconditions for a byte-exact re-run, and
  `semantic` scores how similar its recorded responses are to each other.

Replay fidelity has not been independently evaluated: the support matrix below says what the code
does and what its tests cover, not a measured success rate.

The grouping is wording only. All five are selected with `--mode` and write a
`replay_result.yaml`, and schemas and output call each of them a `mode`.

Every flag of these commands: [CLI reference — nova replay, diff and diagnose](../cli-reference.md#replay-commands-v03).

In the local dashboard (**experimental**), the Runs inspector's **Replay modes** view shows
this page's per-mode contract for one run — what each mode executes, whether tools run live,
whether the network is reachable — with the run's replayability report (classified now by
`replay/_replayability_summary.py:assess_capsule`, beside the capsule's own
`replayability.json`) and the exact command to copy. It starts only modes that execute
nothing; `mocked` and `intervention` are copy-only. (The view lists all five under
one "Replay modes" label.) See
[the dashboard reference](../dashboard.md#replay-workspace-experimental).

> **Release scope.** This page describes the code it is kept with: read it at the tag of the
> release you run. The versions named below say since when a behaviour exists. The following
> shipped in v0.105.0: recorded MCP `call_tool` results served (ADR-0300), the fail-closed
> contract and `--permissive`, async / streamed / Responses API serving and live-network
> reporting (ADR-0304), replay of recorded model errors (**experimental**), the
> transport-record rule (ADR-0305), refusing capsules with no command to re-run,
> **experimental** serving of functions declared with `novafabric.capture.record.tool`
> (ADR-0306 slice 1), and — also **experimental** — `replay.yaml` `tool_overrides`
> enforced inside the replayed process, with `--permissive` needing the ladder flag before
> an unmatched MCP call runs live (ADR-0306 slice 2). In **v0.104.0** and earlier, `mocked`
> replay served recorded responses only for synchronous, non-streaming OpenAI chat
> completions and Anthropic messages, and every tool ran live; rows of the support matrix
> below that cite those ADRs do not apply to those versions. **New in v0.106.0**
> (**experimental**, ADR-0306 slice 4): MCP arguments matched after
> secret redaction, `record.tool` boundaries that called a model or tool served with their
> nested records consumed as covered, and the report-only tool-result echo check.
> Likewise **Google ADK tool serving** through the NovaFabric tool plugin (ADR-0306
> slice 3, **experimental**) is new in v0.106.0, as is **OpenAI Agents
> function-tool serving** through `wrap_tools`. **LangChain / LangGraph tool serving**
> through `novafabric.adapters.langchain_tools.wrap_tools` (ADR-0306 slice 3,
> **experimental**) is new in v0.109.0, as is re-running **framework-adapter capsules** from the
> process invocation they record (ADR-0306 open question 7, **experimental**).

![Two replay modes and three capsule checks](../assets/architecture/replay-modes.svg)

```mermaid
flowchart LR
    C[(Capsule)] --> E{ReplayEngine.run}
    E -->|always| CK["env check (_env_check.py)<br/>tool-schema drift (ADR-0128)"]
    E -->|mocked · default| RQ{"capsule records a command,<br/>or a guarded process invocation?<br/>(_replayability.py)"}
    RQ -->|no| AB["status: aborted<br/>CapsuleNotReplayable · exit 1"]
    RQ -->|yes| M["subprocess re-run<br/>MockModelDispatcher + MockToolDispatcher<br/>serve recorded responses and errors · fail closed"]
    E -->|forensic| F["read-only report"]
    E -->|semantic| S["similarity of recorded<br/>responses (difflib)"]
    E -->|exact| X["byte-exact eligibility check"]
    E -->|intervention · experimental| I["substitute one event,<br/>re-run under mocked semantics<br/>(model substitutions reach the re-run;<br/>tool substitutions do not)"]
    M & AB & F & S & X & I --> R["replays/&lt;ulid&gt;/replay_result.yaml"]
    I --> CC[(counterfactual capsule<br/>replay_mode: intervention)]
```

## What every mode does first

Before it branches, `ReplayEngine.run`:

- in `mocked` and `intervention`, the modes that serve recorded responses, checks
  the capsule's seal first — see [The seal check](#the-seal-check-experimental);
- loads `capsule.yaml`, `replay.yaml`, `env.lock`, `model-calls.jsonl` and
  `tool-calls.jsonl`;
- compares the recorded environment with the current one
  (`replay/_env_check.py:EnvironmentResolver`) and records any differences as
  `env_warnings`;
- re-validates each recorded tool call against its **current** declared schema
  (`capture/schema_validation.py:revalidate_tool_calls`, ADR-0128) and records
  any drift on the result in `forensic`, `semantic`, `exact` and `mocked` (the
  `intervention` path and `--dry-run` compute it but do not report it). Only
  `exact` mode refuses on drift.
  Replays run inside `nova serve` or `nova server` do not evaluate a schema that
  contains `pattern` or `patternProperties` anywhere: the result then says
  `schema_drift_check: not_checked`, and `exact` there is not eligible. Other
  schemas are checked as usual, and `nova replay` checks all of them.
  Every replay evaluates a capsule's schema in a child process with a time
  limit (5 s per payload, 60 s per capsule); a check that does not finish is
  also `not_checked`.
  (works today)
- if any write-permitting ladder flag is passed (`--allow-mutating`,
  `--allow-external-side-effects`, `--allow-unknown-mutation`;
  `replay/_flags.py:ReplayFlags.permits_writes`), evaluates the
  `replay_mutating` policy, writes the decision to the audit log, and refuses
  the replay on a deny or a policy-engine error. The gate sends no roles, so the
  built-in policy (`admin` only) denies whenever `opa` evaluates it. *Changed in v0.106.0:*
  up to v0.105.0 only `--allow-mutating` triggered it.

Every mode writes `replay_result.yaml` (`replay/_result.py:write_replay_result`,
`schemas/replay-result.schema.json`) under `$NOVAFABRIC_HOME/replays/<ulid>/`
(`_paths.default_replays_dir()`, the directory `nova init` creates), or under
`-o <dir>`. Up to v0.106.0 the default was `./.novafabric/replays/` in the current
directory.

### What the result keeps of content

A replay compares recorded content. By default the result does not repeat it
(**works today**): these fields of `replay_result.yaml` hold **keyed digests**
(HMAC-SHA-256 under the installation's `content-digest.key` in `$NOVAFABRIC_HOME`,
created on first use), and the CLI and the dashboard show the same withheld values.

| Field | Below `forensic` / `air_gapped` |
|---|---|
| `intervention.checks[]` (also in the intervention `capsule.yaml`) | `detail` names the field and says the values are withheld; `content_withheld: true`, `expected_digest`, `actual_digest` |
| `schema_drift[].errors[].message` | `(withheld)`, with `content_withheld: true` and `message_digest`; `path` and `keyword` stay |
| File names in the `file_effects` and `file_writes_not_recorded` fidelity checks | the `note` counts files without naming them; `differences[].path`, `excluded[].path` and `.to` are `(withheld)`, with `path_digest` / `to_digest`; files the note only counts are listed in `uncompared[]` by digest; the check has `content_withheld: true` |

- **Verdicts do not change.** `passed`, `equal` and the fidelity verdict are decided on
  the real values and files. A withheld value is never reported as equal because it is
  withheld.
- **Values are kept** when `NOVA_CAPTURE_LEVEL` is `forensic` or `air_gapped` for the
  replay, the levels that already store payloads. The level of the replay counts, not
  the level the run was captured at.
- **No usable key** (wrong permissions, a link, not 32 bytes, a key inside an exported
  directory): neither the value nor a digest is written, and `digest_unavailable` says
  why. A key file is never replaced.
- Digests compare only on the same installation and under the same `key_id`.
- **Not covered:** the replay capsule's and the intervention capsule's call streams
  follow capture's own rules, so without project maskers what the replayed program prints
  and an intervention substitution are stored with only the built-in secret rules applied;
  tool names, check names, field paths, error text, the `replay_contract` block and the
  SHA-256 digests of output streams and file contents are not part of this rule and are
  written as before. Results written by earlier releases are unchanged.
- **Project maskers** (experimental, ADR-0135): when `.novafabric/masking.yaml` is in the
  directory `nova replay` runs in, a `mocked` or `intervention` replay runs its maskers
  over the replay capsule and over the run-derived text of `replay_result.yaml`
  (messages, notes, names, paths). Values NovaFabric defines itself, such as the verdict,
  the check names, `error.type` and the network coverage, are never rewritten, so a
  failing masker cannot change what a replay is judged to be. A config that cannot be
  loaded refuses the replay before the command runs, and so does one that is present but
  unusable (a directory, a dangling or looping link, an unreadable `.novafabric/`).
- **Loading and running maskers takes no code from the capsule:** a config or masker module
  inside the capsule being replayed, or a capsule directory on the process's import path when
  the maskers load, refuses the replay.
  The same holds for what a masker imports: a module found inside the capsule (through a
  link too, or a capsule directory that shares the module's name with `PYTHONPATH=.`) is
  not imported while the maskers load or a `mask()` call runs. While they load, that refuses
  the replay; inside `mask()`, the masker has failed, so what it would have seen is withheld.
  This checks imports, not other ways a masker may read or run a file.
  **Limit: the import guard is up only while the maskers load and while `mask()` runs.** A
  thread a masker starts can import later, outside the guard, between two `mask()` calls or
  after the replay, also from the replayed capsule. That code then runs in the `nova`
  process, nothing records it and the replay is not refused. It takes an unusual masker, one
  whose own thread imports a name the capsule supplies, and an import path that leads to the
  capsule at that moment: the directory holding the capsule is on it already (for example
  through `PYTHONPATH`), or the masker's code adds it. Code already imported from another
  capsule is not covered either.
- **One refused import stops masking for the whole process.** A masker may have carried on
  without the module and kept that choice for later, so after a refusal no masker is loaded
  or called again in that process: every later replay that has project maskers is refused,
  and what a masker already loaded would have seen is withheld. In a long-running process
  (`nova serve`) one such capsule stops those replays until you restart it.
- **That protects the maskers from the capsule, not from the command.** Without
  `--hermetic` the replayed command runs with your permissions and has full power over the
  project's `.novafabric/`, the masker modules and the helpers they import: it can change
  what a helper imported inside `mask()` does in this replay, and what every later run
  loads. Replay a capsule you did not record only with `--hermetic`.
- **What masking does not cover in a replay:** the replayed command's raw output streams
  are written first and masked while the capsule is finalized. Ctrl-C in between removes
  them; a replay process that is killed outright (`SIGKILL`, a power cut) leaves them
  unmasked in the replay directory: delete that directory. The `stdout_sha256` and `stderr_sha256` checks in `replay_result.yaml` are
  digests of the raw streams, so a short, guessable output can be recovered from them.

## The modes

The first two rows are the replay modes, the last three the capsule checks. With
`--dry-run`, no value of `--mode` executes the command.

| Mode | Executes the command? | What it does | Maturity |
|---|---|---|---|
| `mocked` (default) | **Yes**, in a subprocess, with a 600 s timeout | Re-runs `capsule.yaml:command` (a capsule with no command to re-run is refused up front — see [which capsules each mode accepts](#which-capsules-each-mode-accepts)). A `sitecustomize.py` installs `replay/_dispatcher.py:MockModelDispatcher` (recorded responses for the supported model surfaces — sync or async, streamed or not — one queue per API surface) and `MockToolDispatcher` (recorded MCP `ClientSession.call_tool` results, and — experimental, ADR-0306 — results of functions declared with `record.tool` and of wrapped Google ADK, OpenAI Agents SDK, LangChain and Pydantic AI tools, all matched one-to-one). **Fail-closed** on divergence; `--permissive` only reports. Tools on other surfaces run live; the connections replay can observe are reported, not blocked — and in a strict replay an observed connection past loopback (IPv4/IPv6 `connect` on a Python socket) fails the replay (`unserved_network`, below). See [the mocked-replay contract](#the-mocked-replay-contract-adr-0300-adr-0304) and the [support matrix](#support-matrix). | works today (Python workloads, supported surfaces only) — the MCP, async/streamed and error serving shipped in v0.105.0 (error serving is experimental); see *Release scope* above |
| `intervention` | **Yes**, under mocked semantics — not when the capsule has no command to re-run or a fatal check fails | Needs `--intervention-file spec.yaml`. Substitutes one recorded model or tool event as the `InterventionSpec` describes (`replay/_intervention.py`), re-runs everything downstream with the recorded model responses served on the supported surfaces. Changed requests and tool calls are not divergences here, but a model call with no recorded answer is refused and the intervention fails, so its outcome is never read from a live reply; `--permissive` sends it, and the checks then judge a run that reached a live model. The result records `model_calls_live`, `model_calls_refused`, `replay_observed` and the messages, and two yes/no network facts, `network_connection_observed` and `child_process_unobserved`; `nova diagnose` reads any of those as inconclusive (see *Live connections in an intervention* in [the mocked replay contract](#the-mocked-replay-contract-adr-0300-adr-0304)). [What is not detected](#the-mocked-replay-contract-adr-0300-adr-0304) applies (a substituted **model** response reaches the re-run unless replay still answers that call as recorded — a generic-wire call's recorded bytes, a failed call's recorded error — and a substituted **tool** result does not, because tools run live; either way the result records `intervention.substitution_delivered_to_workload: false`, and `nova diagnose` reads it as inconclusive), and writes a minimal counterfactual capsule (`capsule.yaml` with `replay_mode: intervention` and `replay_of_run_id`, plus the call streams), so you can `nova diff` it against the original. The checks, in `replay_result.yaml` and in that `capsule.yaml`, hold keyed digests of the compared values, not the values (see [What the result keeps of content](#what-the-result-keeps-of-content)); at capture level `forensic` or `air_gapped` the `detail` of each check states them, with the secret rules applied. The check itself is decided on the recorded values. The rest of `replay_result.yaml`, in every mode, is written with the secret rules that have a recognisable shape or key name applied (not the bare-hex and bare-alphanumeric ones), so a key in a file name or an error message is masked there; the file still holds tool names and error text. That capsule gets capture's secret scan, with its `redaction-proof.json`, so a secret in a substitution is masked in the files (the re-run workload is still given the value as written); if the scan fails, the capsule is not kept. | experimental (ADR-0086) |
| `forensic` | No | Read-only inspection. Reports call counts, environment warnings and schema drift. | works today |
| `semantic` | No | Scores how similar the recorded model responses within the capsule are to one another: the mean pairwise `difflib.SequenceMatcher` ratio, from 0.0 to 1.0. This is a **text** similarity, not a judgment of meaning, and no live model is called. Bounded: at most 50000 pairs (every pair of 316 responses with text; a pair with an empty response, such as a tool-call-only turn, is free), 180 s (checked between pairs, so how many responses of that size finish depends on the text and the host) and 10000 characters per response. A run past a limit, including one with any longer response, gets no score: `status: failure`, exit `1`, and `divergence_reason` says what was compared. With fewer than two responses, or none with text, there is no score either. `nova session replay` marks a turn with no score `skipped` and the session `partial`, and a turn with any score, even 0.0, `reproduced` (no threshold is applied); `nova evidence attest-replay` attests `not-compared`. | works today |
| `exact` | No | An **eligibility check** for byte-exact replay. It requires a command to re-run, `env.lock` mode `deterministic` and a `gen_ai.request.seed` on every model call, and refuses if there is any tool-schema drift or a line of `model-calls.jsonl` or `tool-calls.jsonl` that cannot be read. It is not eligible either when calls may be missing: `capsule.yaml` names a capture gap, or `capture-health.json` counts a model or tool call as not recorded or cannot be read. Reports `exact_eligible` and `exact_reasons`. | works today |

## Which capsules each mode accepts

`mocked` and `intervention` re-run `capsule.yaml:command`, so they need a capsule that
records a real argv. `replay/_replayability.py:not_reexecutable_reason` is the one
check; it runs before anything is spawned. A capsule has **no command to re-run** when
its `capture_mode` is `sdk-decorator` (written inside a framework call by a framework
adapter in `novafabric.adapters` or by the `@agent` decorator (`novafabric.sdk.agent`); `command` is
a label such as `@langgraph:demo`) or `otel-import` (built from OpenTelemetry spans;
`command` is empty), or when `command` is empty or starts with `@`.

A recorded `command` that holds a redaction marker cannot be re-run either: capture masked
an argument (`--password X` is recorded as `--password [REDACTED:secret-flag-value]`), and
running that copy would pass the marker as the value. Such a capsule is refused before
anything is spawned, with `error.guard: argv_redacted`.

| Mode | `cli-wrapper` capsule (`nova capture`) | No command to re-run (`sdk-decorator`, `otel-import`, empty) |
|---|---|---|
| `forensic` | works | works |
| `semantic` | works | works |
| `exact` | eligibility report | eligibility report: always `exact_eligible: false`, with the reason in `exact_reasons` |
| `mocked` | re-runs the command — unless it records a model call replay cannot serve (below) | **refused** before spawning (an adapter capsule whose recorded process invocation passes every guard is re-run instead, below): `status: aborted`, `error.type: CapsuleNotReplayable` (`replay/_errors.py:CapsuleNotReplayableError`), exit 1; `--dry-run` prints the same `REFUSED:` message and also exits 1 |
| `intervention` | re-runs the command under mocked semantics | emits the counterfactual capsule **without** re-running; `intervention.downstream_reexecuted: false`, `downstream_not_reexecuted_reason` and `substitution_delivered_to_workload: false` say so |

**Adapter capsules that record their process invocation** (experimental, ADR-0306
open question 7, Option 1). Every framework adapter and the `@agent` decorator now also
record how their *process* was started, in the `process_invocation` facet
(`capture/process_invocation.py`): `argv` (the interpreter that ran, then the arguments
as given; the home directory as `~`), `entry_kind` (`script`, `module` for `-m`, `code`
for `-c`, or `interactive` / `stdin` / `unknown`), the entry file and its SHA-256, the
working directory, whether stdin was a terminal, the run's ordinal in its process, and
any loaded module that marks a harness host. `command` keeps the `@framework:name`
label and `capture_mode` stays `sdk-decorator`. `mocked` and `intervention` re-run such
a capsule from that invocation, in the recorded working directory and with stdin
closed, **only when every guard passes**; otherwise it is refused like any capsule
without a command, and `error.guard` names the guard:

| Guard (`error.guard`) | Refused when |
|---|---|
| `facet_malformed` | the facet does not match its shape |
| `entry_not_reproducible` | the process was a REPL, read its program from stdin, or its `sys.argv` did not match what it ran (rewritten argv, frozen app, a directory change before the adapter ran) |
| `long_lived_host` | the entry is a known host (`replay/_replayability.py:LONG_LIVED_HOSTS`: `ipykernel_launcher`, `ipykernel`, `jupyter`, `jupyter-notebook`, `jupyter-lab`, `jupyter-execute`, `ipython`, `pytest`, `py.test`, `uvicorn`, `gunicorn`, `hypercorn`, `streamlit`, `celery`), or a notebook kernel, pytest session, xdist worker or Streamlit app was loaded |
| `argv_redacted` | an argument was redacted as a secret at capture |
| `not_first_adapter_run` | the capsule is the second or later adapter run of its process |
| `entry_file_missing` / `entry_changed` / `entry_not_verifiable` | the entry file is not on this host, its SHA-256 differs from capture, or no digest was recorded. A server replay (`POST /v0/replays`) reads no file a capsule names, so it refuses every `script` and `module` invocation as `entry_not_verifiable`, whether or not the file is there |

One capsule kind is refused before any guard, with no `error.guard`: that of an adapter whose
call reaches a remote agent (`a2a`, `bedrock-agentcore`, `bedrock-agentcore-runtime`). Replay
cannot serve an agent call, so the re-run would call the agent. In a re-run program these raise
instead of calling (`unsupported_surface`), under `--permissive` too: `invoke_agent`,
`invoke_agent_runtime` and every other call of a client from the Bedrock `wrap_client` that is
not a known read (payments, memory and session changes among them), every operation of an A2A SDK
`BaseClient` (so also a framework's remote agent built on it), and every server request of a
LangGraph `RemoteGraph`. Not covered: an A2A transport or HTTP client used directly, the
LangGraph SDK client used directly, a `boto3` client used without `wrap_client`, and fetching an
A2A Agent Card. The known reads of a Bedrock `wrap_client` client are not refused: they reach the service,
and the replay output names each.

In the re-run process the adapters write **no** capsule (the replay writes its own
replay capsule, ADR-0321); they report each run to the replay. A process that makes
more or fewer adapter runs than the capsule recorded diverges
(`adapter_run_count_mismatch`; `replay_contract.adapter_runs_expected` /
`adapter_runs_observed`). The fidelity verdict's `exit_code` check compares the
framework call's recorded outcome with the re-run call's, not the process exit code;
an adapter capsule records no process output, so `stdout_sha256` is not compared and
the verdict is at best `not_compared`. Tested end to end with real LangGraph
(`tests/replay/test_langgraph_adapter_replay_e2e.py`); the other adapters record the
facet and are covered by the guard tests only. Limits: model calls the process makes
outside the adapter's run are not in the capsule and diverge (fail closed); only the
entry file is digested, not the modules it imports; a script that starts a server
in-process is not recognised and is stopped by the 600 s timeout; a low-entropy
secret in an argument is not detected by the redaction pass (as for `nova capture`'s
argv). The working directory is applied to adapter capsules only — a `nova capture`
capsule still runs in the invoking shell's directory. An adapter capsule written
before this change has no facet and is refused with the same message as before.

**Model calls replay cannot serve** (works today, ADR-0319). Capture records an
HTTP call to any model-registry host as a model call — Ollama, the Hugging Face
`InferenceClient`, other providers' raw HTTP — with `gen_ai.system` set. Since
ADR-0320 (Ollama chat/generate) and ADR-0324 (generic wire, both experimental) it
records the response too, and mocked replay serves it; a call whose response was
not recorded (`NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`, an older capsule, a binary,
non-UTF-8 or over-cap body, a client the wire layer does not read) has none. `replay/_servability.py:classify` puts every record of
`model-calls.jsonl` in one class: **servable** (a surface in
`SERVED_SURFACES` serves it: a recorded response or a recorded SDK error),
**not servable** (a logical model call no surface serves, including a served
surface whose response was never recorded), or **transport** (an ADR-0305
transport record, ignored). A strict `mocked` replay of a capsule with any
not-servable call is **refused before spawning**: `status: aborted`,
`error.type: ModelSurfaceNotServable`
(`replay/_errors.py:ModelSurfaceNotServableError`) with
`error.model_calls_not_servable_by_system` (count and endpoint `host[:port]` per
`gen_ai.system`, never a path, query or credential), `model_calls_not_servable`,
exit 1. `--dry-run` prints the same `REFUSED:` message, lists each call as
`[LIVE] model call (<system>, <host>)`, or as `[intercepted, not served (no network)]`
when replay is sure to answer it without the network, and exits 1. `--permissive` runs it and
does not serve the call from the capsule: a call on an SDK method replay
intercepts whose reply was not recorded does not reach the network, while a call
replay does not intercept reaches its server if the workload makes it, unless `--hermetic`
blocks it. It reports
`model_calls_not_servable`, `replay_contract.model_calls_not_servable_by_system`
and a `model_surface_not_servable` divergence, a warning that does not by itself
fail the replay. Before ADR-0319 such a record was ignored and the replay reported
"model calls: 0 of 0 served" and `success` while the call ran live.
`intervention` does not apply this check.

A capsule that does not store the content of a model or tool call (records minimized
by a content policy; an internal, experimental format) is refused before anything
runs: `mocked`, with or without `--permissive` or `--dry-run`, and `intervention`
end `aborted` (`dry_run` for a dry run) with `error.type: ReplayContentWithheld`,
exit 1, since there is nothing to serve or to compare with. A strict `mocked` replay
with an unservable model call keeps the `ModelSurfaceNotServable` refusal above, which
also says the content was withheld and that nothing ran live. A call made inside a
tool call that replay serves is never made, so it refuses nothing.

The same policy applies to A2A task entries, Bedrock AgentCore traces, the event streams (network,
file, memory, guardrail, evaluator, retrieval and the like) and the run's error message. Replay serves
none of them, so they refuse nothing. `nova diff` names the task entries, traces and error message that
were withheld, unless equal digests show that they are the same, and `--assert-no-regressions` then
exits `2`. Without a content policy, what a run below `forensic` leaves out of them is a note that does
not change the exit code: an A2A digest covers the message and task ids, so it differs between any two
runs that use new ids.

## Replayability at capture time (experimental)

Every capsule written through the shared finalization path — `nova capture`, the
framework adapters, the `@agent` decorator, OpenTelemetry import — now carries
`replayability.json`: what a **strict `mocked` replay** of it would do, decided when
the capsule is written instead of when it is first replayed. It is computed by
`replay/_replayability_summary.py:assess` from the redacted streams, with the same
functions the replay engine and `--dry-run` use (`_servability.classify`, the tool
predicates of `_contract`, `_replayability.require_reexecution_plan`,
`PolicyEvaluator.unenforceable_overrides`), so it follows any change to those rules. A
test runs the dry run and the summary over the same capsules and requires the same
refusal, the same unservable-model-call count and the same per-tool decision.

| Field | Meaning |
|---|---|
| `replayable` | `full` — a strict replay would start and serve every recorded call; `partial` — it would refuse (an unservable surface) or start with calls it does not serve; `none` — the capsule cannot be re-run at all (`CapsuleNotReplayable`) |
| `strict_mocked` | `start` or `refuse` |
| `refusal` | the `error` a strict mocked replay records (`type`, `message`, and `guard` / `model_calls_not_servable_by_system` / `tool_calls_not_served_by_surface` as the replay writes them), or `null` |
| `reexecution` | `reexecutable`, `source` (`command` or `process_invocation`) and the refusing `guard` |
| `model_calls` / `tool_calls` | counts: `recorded`, `servable`, `not_servable`, plus `live` (model-host metadata calls), `observed_only` and `not_intercepted` (tools), and `covered` (both; experimental, ADR-0306 r3c): calls recorded inside a tool call a strict replay is certain to serve, never made at replay, counted in no other bucket |
| `reasons` | one entry per reason, in the order the replay checks them, each with `code`, `count`, `refuses_strict`, a `summary` and a `detail` |
| `nothing_recorded` | optional, **experimental**, new in v0.118.0: `true` only when the capsule's call inventory is empty and was read completely: no recorded model call, no recorded tool call, no model or tool call `capture-health.json` says was dropped, no line or report that could not be read, and not a framework-adapter capsule. Never written as `false`: absent means *not established* (every capsule written before v0.117.0 included), not "something was recorded". Coverage metadata about the recording, not a statement that the workload made no call: a call through a client capture does not recognise is recorded as nothing too. `replayable` and `strict_mocked` do not change |

Reason codes: `capsule_not_reexecutable` (with `guard`), `model_surface_not_servable`
(with `by_system`), `tool_surface_not_served` (LangChain tools observed but not passed
through `wrap_tools`; with `result_never_sent_to_a_model` listing the tools whose result
was not kept and never went back to a model — a run's last tool call — so the
model-request echo cannot recover it, ADR-0306 r3b), `tool_override_unenforceable` —
these four refuse a strict replay before anything runs — and `tool_result_not_servable`
(with `cause: result_never_sent_to_a_model` for that same case, `payload_not_recorded`
when payload capture was off otherwise, e.g. `record.tool` at the default `standard`
level, else `other`; a strict replay starts and refuses the call when it is made), `tool_not_intercepted` (a tool on a transport replay does not intercept; it runs
live), `model_metadata_call_live` (an Ollama `/api/tags`-style or Bedrock control-plane
request; it runs live), `model_call_not_recorded` (experimental: the `model-calls.jsonl`
count of `capture-health.json` — a write that failed, or a model call to a host the
registry does not list; a strict replay starts), `tool_call_not_recorded` (experimental: the
`tool-calls.jsonl` count of `capture-health.json` — a capture hook or a write that failed, or
a call that could not be given to one run; a strict replay starts), `record_not_readable` (experimental, with `by_file`: lines
of `model-calls.jsonl` or `tool-calls.jsonl` that are not a JSON record, or a
`capture-health.json` that cannot be read or whose drop count for one of those files is
not a number of zero or more; a strict replay leaves those lines out and starts,
so `replayable` is at most `partial`). `nova replay --dry-run` names the unreadable lines too.

`nova capture` prints one line from it after `Capsule written`. For a capsule with
`nothing_recorded: true` the line says that nothing was recorded and that a strict mocked
replay does not check that the workload made no call, instead of "would serve every recorded
call (0 model, 0 tool)". Another example:
`! replay: strict mocked replay would refuse -- 3 model calls not servable (mistral: 3
(api.mistral.ai)) (see nova replay --dry-run)`, and `nova capture --require-replayable`
exits `4` unless `replayable` is `full` (the workload runs and the capsule is written
first; see the [CLI reference](../cli-reference.md#nova-capture-cmd)).

Limits: the summary is a prediction by the version that captured the capsule — `nova
replay` never reads it and classifies the capsule again, so a later version that serves
more surfaces is not bound by it. It cannot predict calls the capture did not record
(an uninstrumented client, a non-Python child, raw sockets); those can show up only at
replay: an IPv4/IPv6 `connect` on a Python socket as a reported network connection, a
non-Python child in `child_processes_unobserved`, and a connection native code opens itself
(`grpcio`) not at all. The one exception is a model call to a host the
URL registry does not list, counted as `model_call_not_recorded`; `http.client` used
directly is not seen. A capsule written before this change has no
`replayability.json` (unknown); it replays exactly as before. Computing the summary
is fail-open: on an error the file is not written and the capture is not affected.

## The mocked-replay contract (ADR-0300, ADR-0304)

`replay/_contract.py` is the one place that decides what the dispatchers may
serve and how a replay is summarised; the engine and the in-process dispatchers
both use it.

**What is served.** A recorded model call is servable when it belongs to a
served API surface — OpenAI Chat Completions, the OpenAI Responses API (records
marked `extensions["io.novafabric.api_surface"]: "openai.responses"`), or
Anthropic Messages — its `status` is `success`, and it has at least one recorded
choice. Each surface has its own queue, in recorded order; a sync, async or
`stream=True` call to a surface takes the next record from that queue, and a
streamed call gets the record back as the chunk or event stream the SDK would
have produced (ADR-0304).

**A served stream's content and tool-call argument strings are checked, piece by
piece** (experimental). For OpenAI Chat Completions, the Responses API and Anthropic
Messages, capture records where each content and tool-call argument string was cut and
how the argument string was written (compact or spaced JSON, escaped or literal
non-ASCII): lengths and a name, no content
(`extensions["io.novafabric.stream_fragments"]`). Replay serves those strings cut the
same way, and the `stream_bytes` check of the fidelity verdict says whether it could.
Not reproduced, and reported as a difference: any other argument formatting, more than
one content or argument string in one chunk, several text blocks or messages in one
reply, and interleaved choices or tool calls.

Capture also keeps a digest of what every chunk or event held, by field and type name
only. Where replay does not serve the same (an Anthropic citation; a `thinking`,
`redacted_thinking` or server tool block the capsule does not hold, which is every such
block unless the capture ran at `NOVA_CAPTURE_LEVEL=forensic`; a withheld block, or
one that arrived in more pieces than replay serves; a `refusal` or another extra delta
field; a chunk replay has no record of), `stream_bytes` is `null` and the verdict
`not_compared`, never `faithful`.
A role that arrived alone or with the first tool call, and a Responses API
`response.in_progress` event, are served as they arrived.

**Responses event order** (experimental). Capture records the event types in the
order they arrived and the output item each belongs to: names and numbers only
(`events` in `io.novafabric.stream_fragments`). Replay rebuilds the events from the
record and serves them in that order. Events of reasoning, hosted-tool and refusal
output are not served. The generated sequence is served instead for a capsule that
did not record the order, a reply with several messages or with a tool call ahead of
its message, a stream of more than 2000 runs of one event type, and a record that
can no longer fill the order (text redacted since).

**Not checked**, so `stream_bytes` can be equal while these differ:

- the values of fields that are not content or argument strings (ids, timestamps,
  usage counts, log probabilities), and an empty string sent beside another;
- the generic wire surface, which serves the recorded body as it is.

**Ollama and Bedrock streams are compared as bytes** (experimental). Their replies are
rebuilt from the folded record, so capture signs the body as it arrives: how its JSON was
written, and a digest over every line or frame with each content string replaced by its
length and each content number by a mark (`extensions["io.novafabric.stream_body"]`, no
content; the values themselves are the recorded ones replay serves). `stream_bytes` is equal
only when the served body has the same signature. Otherwise it is `null` and the verdict
`not_compared`: a field replay does not serve, or a body no JSON style rebuilds.
Bedrock's `ConverseStream` events carry a random padding field (`p`): it is noise, so it
is dropped from both sides and the served events do not carry it. Whatever the padding
holds is outside the comparison by design, which is about layout only. This is tested
against a loopback server that pads as AWS does, not against AWS itself.

**What `stream_bytes` covers:** where each stream was cut and how it was laid out, not
the values in it. The values served are the recorded ones; what the program did with
them is judged by the other checks. The check's note says so.

A capsule recorded before stream cuts were kept, and that holds a streamed call,
now reads `not_compared`, so `--require-faithful` exits `4` for it; record it
again to compare. The reason is printed and written to `replay_result.yaml`
(`fidelity.reason` and the `stream_bytes` note). There is no option to restore the
earlier verdict. A stream of more than 20000 fragments (one fragment is one content
or argument string in one chunk) also reads `not_compared`: capture does not keep
its cuts, so recording it again does not change that.

(Every SDK call is also recorded by the `httpx` wire
hook, once per HTTP attempt, with no choices; since ADR-0305 those records are
marked `transport`, and they are never served or counted. See
[Model-call record roles](run-capsule.md#model-call-record-roles).)

**Recorded model errors are served too** (issue #16). When the captured call
raised — a rate limit, a 4xx, a 5xx after the SDK's own retries, a timeout or a
connection error — the SDK hook wrote one logical error record carrying
`extensions["io.novafabric.sdk_error"]`: the exception class, HTTP status,
message, parsed error body, request id, and the retry and rate-limit response
headers. That record holds its position in the surface's queue, and the replayed
call there **raises the same SDK exception class** (`openai.RateLimitError` with
`status_code == 429`, `body`, `request_id`, and a synthetic `response` carrying
the recorded status, headers and body), sync or async, streamed or not. Classes
come from an explicit allow-list per SDK (`replay/_model_errors.py:ALLOWED_SDK_ERRORS`:
the `APIStatusError` family, `APIConnectionError`, `APITimeoutError`), looked up
on the SDK package itself — never imported by a name read from the capsule. The
wire hook's record of each HTTP attempt is a transport record (ADR-0305) and is
never served, so a call the SDK retried twice and then completed is served as
the success it was; in a capsule captured before ADR-0305, the legacy fallback
identifies those attempts instead. A recorded error that cannot be rebuilt
faithfully — a class outside the allow-list, a missing status, a body too large
to have been recorded, or a capsule captured before the error detail was
recorded — is the divergence `recorded_error_unreconstructable`.

**Ollama `/api/chat` and `/api/generate`** (ADR-0320, **experimental**). There is no
SDK hook for Ollama: the `httpx` wire hook records these calls (`nova api-proxy` reads
them with the same reader for clients the hook cannot reach), and since ADR-0320
it records the response too — the text (`message.content` or `response`),
`message.tool_calls` as canonical `{id, name, arguments}` refs (`id` only when
Ollama sent one), the finish reason (`tool_calls` when the turn has tool calls,
`length` for `done_reason: length`, otherwise `stop`; the raw `done_reason` is
kept), `prompt_eval_count`/`eval_count` as usage, and the marker
`io.novafabric.api_surface: "ollama.chat"` / `"ollama.generate"`. A streamed
(NDJSON) body — the Ollama API's default, what `langchain_ollama` always uses and
the `ollama` SDK uses with `stream=True` — is never read ahead: the hook copies
the bytes as the workload reads them and writes the record when that read ends. A
body the workload closed before reading it to the end is flagged
`io.novafabric.stream_complete: false`. Because nothing sits above the wire for
these calls, the wire record is the logical call (ADR-0305). In a mocked replay
the dispatcher patches `HTTPTransport.handle_request` and
`AsyncHTTPTransport.handle_async_request` (`httpx`, and `httpx2` when installed):
a `POST` to `/api/chat` or `/api/generate` on a host the URL registry classifies
as Ollama (including `OLLAMA_BASE_URL` / `OLLAMA_HOST`, read at call time) or on
a host the capsule recorded an Ollama call to is answered from that endpoint's
queue, in recorded order, and never reaches the network. A streamed request gets
NDJSON in the recorded chunks, ending with the `done` object; a non-streamed one
gets one JSON object. An exhausted queue (`model_queue_exhausted`), a call to the
other endpoint than the one recorded (`provider_mismatch` / `order_mismatch`) and a
recorded failed call (`recorded_error_unreconstructable`) fail closed. A record
captured before ADR-0320 has no response and no marker: it is never served.
Other Ollama endpoints (`/api/embed`, `/api/tags`, `/api/show`, the
OpenAI-compatible `/v1/...` reached without the `openai` SDK) are generic wire calls
(below) in a capsule recorded since ADR-0324; in an older capsule they are not served
and run live. Not served back: the `context` token array of `/api/generate`, `logprobs`,
and fields Ollama sends inside a tool call beyond its name and arguments.

**Any other registry model host — generic wire** (ADR-0324, **experimental**). A call
to a host the URL registry classifies as a model provider (Mistral, Cohere, Together,
Replicate, Hugging Face Inference, Gemini REST once its host is in the registry, or an
OpenAI-compatible local server you add with a registry override) is served with no
provider-specific code, when it went through `httpx`/`httpx2`, `requests` or `aiohttp`
(`aiohttp` only when captured with `NOVA_CAPTURE_LEVEL=forensic`),
no SDK call was open (an OpenAI/Anthropic SDK call is recorded and served by its SDK
hook) and
no dedicated server claims it (Ollama chat/generate, Bedrock Converse). At capture the
wire hook keeps, besides the request it always kept: the marker
`io.novafabric.api_surface: "generic-wire"`; `io.novafabric.wire.request` — method,
path and a SHA-256 digest of the canonical query (sorted, credential parameters removed,
see *match key versions* below) and body (JSON key-sorted, top-level
`request_id`/`timestamp`/`nonce` removed), never the body itself; and
`io.novafabric.wire.response` — the status, the allowlisted response headers
(`content-type`, `retry-after`, request ids, rate-limit headers; never `set-cookie`,
`location`, auth challenges or framing headers) and the body as UTF-8 text chunks in the
order the workload read them. A streamed body is copied as the workload reads it, never
read ahead, and the record is written when that read ends (closed early:
`complete: false`, the delivered chunks only). Mocked replay serves such a record as far as it was read, and
a read past that raises the client library's broken-connection error
(`RemoteProtocolError`, `ChunkedEncodingError`, `ProtocolError`, `ClientPayloadError`)
instead of ending like a whole reply, so a workload that stops where the captured
run stopped sees no difference (works today from a checkout; v0.129.0 served the
start of the body as a complete one). Bodies are stored as text so the
finalize-time secret scanner redacts them like every other value. They are stored at
every capture level, exactly like OpenAI responses; `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`
stores none. Not recorded (the record says why in
`io.novafabric.response_not_recorded`, and a strict replay refuses it, ADR-0319): a
request that raised before a response, a body whose read raised part-way (the record is
`status: "error"`), a body still unread when capture ended (`status: "partial"`),
a streamed body in an encoding capture cannot
decode (`gzip`/`deflate` are decompressed, and over `httpx`/`httpx2` `br`/`zstd` are
decoded with the client library's own decoder; all are served as plain text), a
body that is not UTF-8 text, a body over 8 MiB or 65 536 chunks.
In a mocked replay — only when the capsule holds such a record — the dispatcher
answers these requests at the `httpx`/`httpx2` transport, at `aiohttp`
`ClientSession._request` and at `urllib3`
`HTTPConnectionPool.urlopen` (how `requests` sends), one record per request in recorded
order. The request must match the record: same method, same registry `gen_ai.system`
(not the literal `host:port`, so a local server on another port still matches), same
path and same canonical digest; headers are never compared, so a new token, request id
or signature still matches. A different request is the divergence
`wire_request_mismatch` (it names method, system and path, never the request text):
strict replay refuses the call and nothing reaches the network; `--permissive` runs it
live and counts it. The served response carries the recorded status, headers and
chunks — a recorded `429` that the client retried is served back, then the success —
and the client library parses them exactly as it parsed the network body. Served calls
count under the `generic-wire` queue.

**Match key versions** (**experimental**). `v` in `io.novafabric.wire.request` says which
query parameters the digest leaves out:

| `v` | Left out of the digest |
|---|---|
| 1, or absent | `key`, `api_key`, `apikey`, `api-key`, `x-goog-api-key`, `access_token`, `token`, `sig`, `signature`, `x-amz-*` |
| 2 (recorded now) | those, and every other name the recorded-URL mask knows (`password`, `client_secret`, `subscription-key`, `refresh_token`, …), also nested (`user[password]`, `token[]`) |

`code`, `filter[key]` and `filter[code]` stay in the digest: they usually hold a plain value.
So does a pagination cursor (`page[token]`, `next[token]`, `page_token`, `cursor`), or one page's
answer would be served for another; the recorded URL still masks the value of `page[token]`.
A replay computes the key by the version its recording names, so a version 1 capsule matches
exactly as before and is never rewritten: a `password` rotated since such a recording is
still a `wire_request_mismatch`. A version this NovaFabric does not know is a
`wire_request_mismatch` too, with `key_version` in its `differs`. A NovaFabric from before
version 2 ignores `v`: it serves a version 2 record whose query held none of the added names,
and otherwise reports `wire_request_mismatch` (`digest`). Two calls that differ only in a
credential share a key; they are served in recorded order, one record per request. Only
query parameters are left out: a credential inside the request **body** is still covered by the
digest in both versions.

**Whichever `httpx` transport the client uses** (ADR-0324 amendment, **experimental**).
Capture records at `Client.send`, above the transport, so a call is recorded the same
whether the client sends through `httpx.HTTPTransport` or through its own transport —
`httpx.MockTransport`, a `BaseTransport` subclass that delegates to `HTTPTransport`
(what proxy, retry and caching libraries do), an `HTTPTransport` subclass that overrides
`handle_request` — sync or async, `httpx` or `httpx2`. Mocked replay matches that: it
wraps the transport the client picks for each request (`Client._transport_for_url`)
when that transport is not a serving seam itself, so Ollama and generic-wire calls
through it are served from the capsule, or refused under strict, **before the workload's
transport runs**; auth flows, redirects, event hooks and cookies still run as for a
served `HTTPTransport` call. A request the replay does not claim reaches the workload's
transport unchanged, and what that transport then sends is judged where it is sent: an
in-process app behind `WSGITransport`, `ASGITransport` or a `TestClient`, a `MockTransport`
handler or a transport that rewrites the URL sends nothing a strict replay would refuse
directly. A call that runs live under `--permissive` is counted once in
`model_calls_live` and named (surface and `gen_ai.system`) in the replay capsule's
`model-calls.jsonl`, even when the custom transport hands it on to an `HTTPTransport` on the
same thread or asyncio task:
a request is served or counted once, at the outermost seam that serves or counts it (so
under `--permissive`, what an in-process app sends while answering a request already counted
is part of that one count). Likewise an SDK call that
replay refuses and `--permissive` runs live (e.g. `openai.completions.create`) is counted
at the SDK method and is never claimed again by the generic wire engine on its way out.
Before this, such a call bypassed serving: its record stayed unconsumed (a strict replay
failed with `model_calls_unconsumed`) and `--permissive` reported `model_calls_live: 0`.

**`aiohttp` calls** (**experimental**, **opt-in**). Response bodies are stored only when
the capture runs with `NOVA_CAPTURE_LEVEL=forensic`. At every other level, `air_gapped`
and the default included, the record keeps the request attributes and no response, and a
strict replay refuses the call. `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records no body
at any level. The replay itself needs no setting. With the opt-in the record is the same
as for `httpx`; it is written
when the workload's read of the body ends (read to the end, released, closed or collected).
A mocked replay answers at `ClientSession._request` with an `aiohttp.ClientResponse` built
from the record: nothing is resolved or connected, the body arrives one recorded chunk per
read, and `raise_for_status` applies as for a live response. A request the capsule does not
hold is refused as above. Not the same as a live call: client middlewares and trace configs
do not run, response cookies are not set, and `resp.history` is empty. Also not recorded, so
a strict replay refuses them: a redirected response, a body read compressed
(`auto_decompress=False` with a `content-encoding`), and a request body that exists only by
consuming it (`FormData`, a file, an iterator). `ClientSession.ws_connect` is not recorded or
served. Capsules recorded earlier, or without the opt-in, hold no `aiohttp` responses:
re-capture with it to replay them.

**A model call with no recorded answer is not sent** (**experimental**). A strict `mocked`
replay, with or without `--require-faithful`, `--refuse-undeclared` or
`--allow-request-changes`, and an `intervention` replay refuse such a call before it leaves
the process, and fail; `--permissive` sends it, prints it and records it, except a served SDK
call with no recorded response left, which gets an empty reply with a warning and is neither
sent nor counted live. On the served surfaces the refusal is the existing one
(`model_queue_exhausted`, `provider_mismatch`, `wire_request_mismatch`,
`unsupported_surface`). Below them, a request no seam claims is judged at the last Python
method before the network — `httpx`/`httpx2` transports, `aiohttp`
`ClientSession._request`, `urllib3` `HTTPConnectionPool.urlopen` (which `requests` sends
through). A `POST` there is the divergence `unrecorded_model_call`, is refused
(`ReplayUnrecordedModelCallError`, naming host and matched path suffix only) and, under
`--permissive`, is counted in `model_calls_live` (or `model_calls_blocked`, below) and listed in the replay capsule, when
any of these holds:

- its path ends in `/chat/completions`, `/completions`, `/responses`, `/embeddings`,
  `/messages`, `:generateContent`, `:streamGenerateContent`, `/api/chat` or `/api/generate`
  (Ollama), `/v2/chat` (Cohere), or is an AWS Bedrock runtime route
  `/model/<modelId>/converse`, `/converse-stream`, `/invoke`, `/invoke-with-response-stream`
  or `/invoke-with-bidirectional-stream` (case, percent-encoding, `.` and `..` segments, a `;`
  parameter and a trailing slash do not matter), on **any** host: loopback, a proxy, a base URL
  the URL registry does not list. An action name alone, such as `/invoke`, is not a match;
- its body is a JSON object that names a model and holds its input, on any host and path
  (Cohere `/v1/chat`, Ollama `/api/embed`, a local gateway's own route): a `model` string with
  `messages`, `contents` or `texts` (a list), `prompt`, `input` or `inputs` (text or a list;
  `input` may also be an object holding `messages` or `prompt`), `query` with `documents`, or
  Cohere v1's `message` with `stream`, `chat_history` or `preamble`; or `modelId` with
  `modelInput` (Bedrock `/async-invoke`). A `model` field alone is not a match, so an ordinary
  local API that has one is still reached;
- it goes to a `host:port` the capsule recorded a model call to (the records' `endpoint`),
  or to a host the URL registry classifies as a provider the capsule recorded calls for (the
  Anthropic hook records no `endpoint`, so `api.anthropic.com` is known only this way), on any
  path except metadata and control-plane requests (Ollama `/api/tags`, `/api/show`,
  `/api/version`, `/api/ps`; the Bedrock control plane).

One exception: a body that is one bare JSON-RPC 2.0 message is left alone on `/messages` and,
on a recorded host, on a path that is not in the first list (MCP's SSE transport posts its
handshake to `/messages/`). Every other path in that list is judged whatever the body holds.

Before this the request ran, and one to a host the engine did not know read `success`. The
first rule is a fail-closed choice: a `POST` to such a path that runs no model (an
application's own `/messages`, `/api/chat`, `/api/generate`, `/v2/chat` or
`/model/<id>/invoke` route, an `httpx.MockTransport`, a `TestClient`) is refused as well, and
`--permissive` is the way to send it. So is a `POST` of a model-request body to an
application's own API, on any path. Hosts are compared exactly, as `host:port`
with case, a trailing dot and punycode normalised; a registry entry must be the request's
host, never a substring of the URL, so a look-alike host (`api.anthropic.com.proxy.example`)
or a host in the query string does not count. A user URL-registry entry is used as a host
only: a `substring` entry with a path (`proxy.example/openai`) or a leading dot
(`.example.com`) names no host here. A missing call is unchanged:
`model_calls_unconsumed`.

**What is not detected**, and still leaves the process:

- a `POST` to any other path on a host the capsule recorded no call to, when its body is not
  recognised: a stream, a file or a form (never read to look), a compressed body, one over
  16 MiB, or JSON that does not name the model beside its input (the model is in the URL or is
  a server default). Past loopback, a connection replay observes still fails a strict replay
  (`unserved_network`). **Over loopback it is only counted**, so the replay can end
  `status: success`, exit 0, with a `diverged` verdict; replay cannot tell such a request from
  one to a local database, which is meant to work. `--require-faithful` exits 4 for it and
  `--hermetic` blocks it;
- `GET` requests and WebSockets;
- `urllib.request`, `http.client`, `urllib3`'s `HTTPConnection.request` without a pool,
  `pycurl`, `grpcio` and other native transports;
- programs that are not Python, and child processes started without the replay's environment
  or with `python -S` / `-I`;
- an `aiohttp` redirect, followed below the patched method;
- a URL that `aiohttp` client middleware rewrites, below the patched method;
- `urllib3`, `requests` or another hooked library re-imported or reloaded after replay
  installed its hooks;
- an in-process stand-in that answers below the SDK method replay replaced: it reaches no
  transport at all;
- any method but `POST` (a `PUT` or `PATCH` to one of the paths above is sent, and a strict
  replay can end `success`);
- a JSON-RPC 2.0 message on `/messages`, or to a recorded host on a path that is not a
  model-API path, when a server runs a model for it (an MCP tool, an agent protocol). Such a
  message is left alone on purpose (see above). Only a body holding nothing but JSON-RPC
  members passes, so a request with `model` or `messages` is judged as usual.

**One client stalls.** An MCP SSE server whose message path is a model-API path other than
`/messages` (`/api/chat/`, for example) is not exempt: the POST is refused, and the client
waits in strict replay until its own time limit or the replay's. `--permissive` sends it and
counts it as a model call.

Two reports can be off. Under `--permissive`, a custom transport that sends from another
thread is counted a second time there. Under `--hermetic` on Landlock, a call a stand-in
transport answers in the process (`httpx.MockTransport`) is still answered, but reads as
blocked and is recorded `denied`.

**Live connections in an intervention** (**experimental**). Tools run live in an intervention,
so a tool may read or change a live service, and the outcome may follow from that and not
from the substitution. This includes an MCP tool that is itself an agent: an intervention calls
it again, with whatever it changes (see
[what a mocked replay and a re-run reach](#what-a-mocked-replay-and-a-re-run-reach)). The result therefore records, as yes/no, what the network observers of a
[mocked replay](#the-mocked-replay-contract-adr-0300-adr-0304) saw: `network_connection_observed`
(an IPv4/IPv6 `connect` or datagram from the replayed Python process or a Python child that
reported in, loopback included) and `child_process_unobserved` (a child process whose network
activity is unknown, so it could have connected to anything). Either one makes `nova diagnose`
answer `INCONCLUSIVE`, never `CONFIRMED` or `REFUTED`; the replay's own status does not change.
This also applies to a connection that changed nothing, such as a version check.

Not detected, so a verdict can still rest on a live service: connections native code opens
itself (`grpcio`, `uvloop` TCP and other native transports), Unix sockets (a local database or
the Docker daemon reached through one), DNS lookups, and anything a tool reads that is not on
the network, such as files, environment variables or the clock. A mocked replay lists the
native transports and Unix sockets as `network_observation_gaps`, and on Linux reads `partial`
when another [compiled library that can open connections](#unlisted-compiled-libraries) was
loaded; an intervention result says neither.

**A library that arrives late.** A hooked library (`openai`, `anthropic`, `httpx`, `httpx2`,
`urllib3`, `aiohttp`) that could not be imported when the replay installed its hooks carries
none. Replay watches for it: once an import of it succeeds, the import is refused with the
divergence `unhooked_library` and the replay fails (an intervention reads it as not observed,
so inconclusive). `--permissive` allows the import, reports it, and counts none of its calls.
An import that still fails is left alone. A module of your own with one of these names counts
as that library.

**An incomplete event log** (**experimental**). Replay scores a run from the event log the
replayed process writes, and a write never raises into the workload. Each line carries its
writer's id and a per-writer sequence number (`log_writer`, `log_seq`). Each writer also
keeps a ledger beside the log (`<log>.<pid>.<writer>.ledger`): opened at its first event in a
process, then rewritten in place, after each line is written or fails, with the first and
last number it tried to write. The rewrite needs no new space and no permission on the log,
and the engine needs no later line to see a loss. Any of these is the divergence
`event_log_incomplete` under every policy, so the `divergence` check fails and the verdict is
never `faithful`; a strict replay fails:

- a number the ledger holds that the log lacks, or a gap in one process's numbers;
- numbered lines whose writer left no ledger (it could not be created);
- a ledger that does not read: empty (its first write failed), torn or malformed.

Before this a lost line was simply missing: a lost `model_live` read as no live call. An
event log from before the numbering (no `log_seq`, no ledgers) is judged as before. Limits:
the ledger follows the line, so a process killed between a failed line and its ledger
update hides that one line; a writer that can write neither a line nor its ledger leaves no
trace (its process is then missing from the log, which the observation checks already
refuse as evidence); on a copy-on-write file system the rewrite in place may itself need
space.

**AWS Bedrock `Converse` and `ConverseStream`** (**experimental**). `boto3` sends
every Bedrock runtime call through `urllib3`, so the `urllib3` wire hook records it
(`gen_ai.system: aws.bedrock`), and it now records the response too: the text
blocks (concatenated), `toolUse` blocks as canonical `{id, name, arguments}` refs
(`id` = `toolUseId`), the finish reason from `stopReason` (`end_turn` and
`stop_sequence` → `stop`, `tool_use` → `tool_calls`, `max_tokens` → `length`,
guardrail and content-filter stops → `content_filter`; the raw value is kept),
`usage`, and the marker `io.novafabric.api_surface: "aws.bedrock.converse"` /
`"aws.bedrock.converse_stream"`. The request side gets `gen_ai.request.model`
from the URL (`/model/<modelId>/converse`, URL-decoded, e.g.
`qwen.qwen3-32b-v1:0`), `inferenceConfig` as the sampling attributes, the
`messages` as sent (Bedrock content blocks, which have no `type`;
`model-call.schema.json` accepts an object with exactly one Converse
`ContentBlock` member), except that inline media becomes a
[media reference](../cli-reference.md#nova-media-experimental-adr-0125), and a keyed digest of each of
`system` / `toolConfig` / `additionalModelRequestFields`, never the value, under
`io.novafabric.bedrock.request` (captures from earlier versions hold the values).
botocore reads the body itself, so the hook never does: it copies the bytes as
botocore reads them (at once for `Converse`, as the workload iterates for
`ConverseStream`) and writes the record when that read ends; a stream closed
early is flagged `io.novafabric.stream_complete: false`. The SigV4
`Authorization` and `X-Amz-*` request headers are never recorded. A host is
classified as Bedrock by the URL registry (`bedrock-runtime.*`) or, at call time,
by `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` / `AWS_ENDPOINT_URL_BEDROCK` (botocore's
service-specific endpoint variables); a custom `endpoint_url` passed in code to
another host needs a registry override. In a mocked replay the dispatcher patches
`urllib3.connectionpool.HTTPConnectionPool.urlopen`: a `POST` to
`/model/<id>/converse` or `/converse-stream` on such a host, or on a host the
capsule recorded a Bedrock call to, is answered from that API's queue, in
recorded order, and never reaches the network; botocore parses the served bytes
with its own parser (an event stream for `ConverseStream`, re-encoded from the
recorded events). Serving is positional, so a request signed with other
credentials or at another time is served the same. Of the response headers only
`date`, `content-type`, `content-length`, `connection`, `x-amzn-requestid` and
`x-amzn-errortype` are recorded and served, so any other header in
`ResponseMetadata.HTTPHeaders` is absent on replay. A recorded HTTP error is
served back with its status and body: botocore raises the same `ClientError`, and
a throttle botocore retried at capture is retried the same way at replay,
reaching the recorded success. An exhausted queue, a `ConverseStream` call where
`Converse` was recorded (or the reverse) and a call that failed without a
response (the request raised, or the body failed part-way) fail closed; botocore
hands such a refusal to the workload wrapped in its own `HTTPClientError`, and
the divergence is in the replay result. The echo check reads Bedrock `toolResult`
blocks, so a tool result the replayed workload sends back that differs from the
recorded one is reported (report-only). `InvokeModel` (provider-specific bodies)
is recorded without a response and refused; control-plane calls (the `bedrock`
client, e.g. `ListFoundationModels`) run no model, so they are not refused and run
live. Replay still needs AWS credentials of some kind in the environment, because
botocore signs every request before it is sent (dummy values are enough); with
none, botocore's credential chain may contact the instance-metadata endpoint,
which runs live and is reported.

A recorded tool call is
servable when it is an MCP `tools/call` with a tool name; a call captured both by
the in-process MCP hook and by `nova mcp-proxy` counts once.

**Declared Python tools** (ADR-0306 slice 1, **experimental**). A function the
workload decorates with `novafabric.capture.record.tool` is a second intercepted
tool surface, `novafabric.capture.record.tool`. Under `nova capture` each call
writes one `tool-calls.jsonl` record with `transport: "python"` and the marker
`extensions["io.novafabric.tool_surface"]: "python.function"` (no schema change).
In a mocked replay, `MockToolDispatcher` registers a server with the façade, and
the decorator asks it **before the function body runs**. The record is served
only when capture marked it `io.novafabric.result_codec: "json-v1"`: arguments
and result were kept (capture level `forensic` or `air_gapped` —
`NOVA_CAPTURE_LEVEL`; at lower levels only digests are kept), every argument was
JSON-native (exclude others with `ignore=`), the result was JSON-native and at
most `NOVAFABRIC_TOOL_RESULT_MAX_BYTES` (default 1 MiB).

**Nested boundaries** (ADR-0306 slice 4, **experimental**, since v0.106.0). A
decorated function may itself call a model, an MCP tool or another decorated
function. Capture marks every record written inside it with
`io.novafabric.within_tool_call_id` and counts them on the boundary
(`io.novafabric.nested_records`). When replay serves the boundary, its body never
runs, so those calls are never requested: they are consumed as **covered** —
nested boundaries transitively — and the model queue skips their positions in
place, so the calls after the boundary still get their own recorded answers.
Covered records are counted (`model_calls_covered`, `tool_calls_covered`, and
`covered` per tool surface), never served and never left over. A nested call made
from a raw thread inherits no context and is not marked; its record stays in the
queue and a strict replay fails closed. Capsules captured by v0.105.0 marked such
a boundary not servable with a fixed reason; replay recognises that exact reason
and serves them without re-capture.
A recorded exception is raised again as the same class only when it is a builtin
`Exception` subclass; anything else is `ReplayRecordedToolError`. Results are
decoded as JSON only — never unpickled or imported by name.

<a id="tool-record-cost"></a>**What a tool record costs at the default capture level**
(**experimental**; `record.tool` and the tool seams below share this code). Below `forensic`
the values are not kept. The call's thread masks the arguments and the result with the secret
rules and keeps a digest of each masked value.

- **Results** are bounded: only a result of up to 64 KiB of canonical JSON is scanned and
  digested. A larger one keeps no digest.
- **Arguments** have no such bound, because replay matches a call on their digest. The work
  grows in proportion to their size.
- **The rate depends on the shape**, because every string and key is read on its own. Measured
  on one laptop, one warm process: a plain-text result of 64,000 bytes took 30–110 ms; 1,000
  small records (60 kB) took about 0.35 s; the slowest shape tried, 16,000 one-character
  strings (64 kB), about 1.1 s. Arguments of 1 MiB took 1.4–4.2 s.

**Google ADK tools** (ADR-0306 slice 3, **experimental**, since v0.106.0). A workload
that passes `novafabric.adapters.google_adk.make_tool_plugin()` **first** in its
ADK `Runner(plugins=[...])` gets a third intercepted surface,
`google.adk.tools.BaseTool`, built on the way ADK documents to skip a tool: a
plugin `before_tool_callback` that returns a value "will stop the tool execution
and return this response immediately" (google-adk 2.11.0,
`google/adk/plugins/base_plugin.py:297-319`; honoured at
`flows/llm_flows/tools/_caller.py:773`). Under `nova capture python …` each ADK
tool call writes one record with `transport: "python"`, the marker
`io.novafabric.tool_surface: "google.adk.tool"` and the model's
`io.novafabric.adk_function_call_id`, using the `record.tool` codec (same
capture-level, JSON, size-cap and redact-then-hash rules). In a mocked replay the
plugin asks `MockToolDispatcher`'s ADK server first, and a served call returns the
recorded result without running the tool (a recorded `None` is served as
`{"result": None}`, the function response ADK would have built). A call is
**not served** when the tool raised (ADK wraps an exception from a plugin
callback in `RuntimeError` and skips the `on_tool_error` callbacks, so the
failure cannot be replayed faithfully), changed `tool_context.actions` (state,
artifacts, transfer, escalation, confirmation — serving would drop the effect),
is long-running, or wrote model/tool records inside the call. The plugin steps
aside for ADK `McpTool`s (the MCP surface serves them) and for functions already
declared with `record.tool`. The mutation class that gates `--permissive` and
`allow: true` is declared in the plugin (`make_tool_plugin({"lookup": "read-only"})`,
default `unknown`), never read from the capsule. It is tested on `nova capture
python …` capsules only. A capsule written by the ADK *capture* plugin
(`make_plugin()`) carries the pseudo-command `["@google-adk:run"]`; mocked replay
re-runs the process invocation it also records when every guard passes (ADR-0306
open question 7, experimental, not tested end to end for ADK) and refuses it
(`CapsuleNotReplayable`) otherwise.

**OpenAI Agents SDK function tools** (ADR-0306 slice 3, **experimental**, since v0.106.0). A
workload that passes its tools through `novafabric.adapters.openai_agents.wrap_tools()`
gets a fourth intercepted surface, `agents.FunctionTool`. **The SDK documents no way to skip
a tool**, so this seam is different in kind from the ADK one: `wrap_tools` returns a copy
of each `FunctionTool` whose `on_invoke_tool` is replaced by an invoker that asks the
registered handler first and otherwise delegates to the SDK's own invoker (so the SDK's
failure handling, approval preparation and sync marker still apply). It is an
**undocumented seam**, probed against `openai-agents` 0.17.x: the replacement is reached by
`Runner.run`, `Runner.run_streamed`, parallel calls, `Agent.clone` and `Agent.as_tool`, and
a `needs_approval` tool still interrupts the run before it; the end-to-end tests are in
`tests/replay/test_openai_agents_tool_replay_e2e.py`. Not probed: tool timeouts and tool
guardrails. Capture writes one `transport: "python"` record per call with
`io.novafabric.tool_surface: "openai.agents.tool"` and the model's
`io.novafabric.openai_agents_call_id`, using the `record.tool` codec. The same server logic
as the ADK one serves it (shared code): a served call returns the recorded value before the
body runs (a recorded `None` is served as `None`). An unmatched or unservable call is
refused before the body runs; the SDK re-raises the refusal as `UserError`, and the
divergence is in the event log first, so a workload that swallows it still fails the
replay. A call is **not served** when it made nested model/tool calls (this includes
`Agent.as_tool` and a tool that calls a `record.tool` helper) or its result is not JSON.
An exception the SDK's failure handler turns into a model-visible string is recorded as
that string; an exception that escapes is recorded as a failure and never served. The seam
steps aside for functions already declared with `record.tool`. The mutation class is
declared in `wrap_tools({"lookup": "read-only"})` (default `unknown`), never read from the
capsule. Only `nova capture python …` capsules can be replayed, and only tools passed
through `wrap_tools` are covered.

**LangChain / LangGraph tools** (ADR-0306 slice 3, **experimental**, new in v0.109.0). A
workload that passes its tools through `novafabric.adapters.langchain_tools.wrap_tools()`
gets a fifth intercepted surface, `langchain_core.tools.BaseTool`. LangChain documents no
hook that can *answer* a tool call for every caller: callbacks such as `on_tool_start`
only observe, and LangGraph's `ToolNode(wrap_tool_call=...)` short-circuit covers
`ToolNode` only, has to build the `ToolMessage` itself and is a single slot the workload
may already use. `wrap_tools` therefore returns a copy of each `BaseTool` whose class is a
generated subclass of the tool's own class. Its `run` / `arun` overrides note the input the
model sent and the `ToolCall` id in a context variable and delegate unchanged; its
`_run` / `_arun` overrides (the body hooks LangChain documents for implementing a tool,
given the parent's signature so LangChain's `run_manager`, `RunnableConfig` and
injected-argument introspection is unchanged) ask the registered handler before the
parent's body runs. A served value is returned *as the body's result*, so input
validation, callbacks, `response_format` handling and the `ToolMessage` are LangChain's
own. The construction is NovaFabric's, not a LangChain extension point; it was checked
against `langchain-core` 1.8.3 and `langgraph` 1.2.23 (`langgraph-prebuilt` 1.1.3), and
the end-to-end tests are in `tests/replay/test_langchain_tool_replay_e2e.py` (a real
`StateGraph` with `ToolNode`, sync and async, including one whose model calls go through
the real `openai` SDK and are served too). Capture writes one `transport: "python"` record
per call with `io.novafabric.tool_surface: "langchain.tool"` and the model's
`io.novafabric.langchain_tool_call_id`; arguments are filtered to the tool's
`tool_call_schema`, so values `ToolNode` injects (state, store, runtime, call id) are not
part of matching and are named in `io.novafabric.ignored_arguments`. The ADK server logic
serves it (shared code). A call is **not served** when its body raised (including a
`ToolException` that `handle_tool_error` turned into a message), or returned a non-JSON
value — a `content_and_artifact` tuple, or a LangGraph `Command` that cannot be rebuilt
exactly (a `Send` in `goto`, an update value that is neither JSON nor a list of
`ToolMessage`s answering the call). A `ToolMessage` whose fields are all JSON is served
(ADR-0306 r3), and so is a `Command` that can be rebuilt (ADR-0306 r3b, **experimental**:
a JSON envelope at capture, a real `Command` at replay, its messages answering the
replayed call; `tests/replay/test_langgraph_command_results_e2e.py`). A call whose body made model or tool calls — a
sub-agent tool such as deepagents' `task` — is served like a nested `record.tool` boundary
(ADR-0306 r3b, **experimental**): its body never runs, and the records written inside it
are consumed as covered (`tests/replay/test_langchain_nested_tool_serving_e2e.py`). A refusal is raised from the body; `ToolNode` re-raises it by
default, and the divergence is in the event log first either way. The seam steps aside for
`langchain_mcp_adapters` tools (served on the MCP surface) and `record.tool` functions. The
remaining framework seams (LlamaIndex, CrewAI) are **planned**.

**Pydantic AI function tools** (ADR-0306 slice 3, **experimental**). An agent with
`novafabric.adapters.pydantic_ai.make_tool_capability()` first in its `capabilities` gets a
sixth intercepted surface, `pydantic_ai.toolsets.FunctionToolset`. It uses public API of the
library (`get_wrapper_toolset`, `visit_and_replace`, `WrapperToolset.call_tool`), checked with
`pydantic-ai-slim` 2.84.0 only. The call is answered at each **leaf** toolset, not in
`wrap_tool_execute`, because only there do approval checks and `before_tool_execute` hooks
still run first (`tests/replay/test_pydantic_ai_tool_seam_probe.py`). The server is the ADK
one (shared code): one-to-one by the model's tool call id with the same name and arguments, or
by name and arguments; refused before the body runs otherwise. A call of any toolset other
than a `FunctionToolset` is recorded and refused, because an answer there could skip a check
inside it; an `MCPToolset` and a `record.tool` function keep their own surface. Mocked replay
also sets `PYDANTIC_AI_NO_VERSION_CHECK`, so that the library's daily update check is not an
unrecorded connection. The limits are listed in the
[CLI reference](../cli-reference.md#pydantic-ai-adapter).

**The fidelity verdict of a LangGraph run** (experimental). A LangGraph agent captured with
`nova capture python …` at `NOVA_CAPTURE_LEVEL=forensic`, with its model and tool calls
served, can read `faithful`; the end-to-end test agent, whose tools write no file, does.
An extra or dropped tool call, a call moved to another model turn and a changed recorded
tool result read `diverged`. A capsule written by the LangGraph `wrap()` adapter records
neither the process output nor file effects, so it is never `faithful` (`not_compared`
when nothing differs). A served tool body does not run. If it wrote a file through Python
that nothing else in the replay writes, or started a program not shown to report its file
writes (a shell, for one), the verdict is `not_compared`. What capture cannot observe is
not compared, and the verdict can still read `faithful`: directory creation and removal,
writes by native code that raises no Python audit event (`ctypes`, HDF5, DuckDB, SQLite
`ATTACH`), and effects outside the file system, such as a request the tool sent
([what `faithful` covers](#what-faithful-covers-the-supported-scope)).

**LangChain tools that were not wrapped** (**experimental**, new in v0.109.0). While capture or
a mocked replay is active, an *observer* also patches `BaseTool.run` / `arun` and, on a
tool class's first call, the class that defines its `_run` / `_arun` (restored on
uninstall; applied by a post-import hook when the workload imports
`langchain_core.tools.base`, never by NovaFabric importing it). Every other `BaseTool`
execution then reaches the same handler with `wrapped=False` and mutation class
`unknown`. Capture records it like a wrapped call, plus
`io.novafabric.langchain_tool_seam: "observed"` and a `not-servable` codec — it is never
served, because ADR-0306 D1 serves declared tools only and this does not change that
default. Mocked replay treats such records like an unservable model surface (ADR-0319):
a strict replay refuses to start (`ToolSurfaceNotServed`, exit 1, also under `--dry-run`),
and `--permissive` runs the workload. At replay the observer emits a `tool_live` event for
every unwrapped tool body that runs (consuming the record it matches), so the call is in
`tool_calls_live`, `tool_calls_by_surface` and `tool_calls_live_by_tool`, and the fidelity
verdict cannot be `faithful` — also for a capsule that recorded no tool call at all, which
nothing can refuse up front. A `replay.yaml` `allow: false` override refuses the call
before its body runs. Evidence: `tests/replay/test_langchain_unwrapped_tool_accounting_e2e.py`.

**How tool calls are matched** (`ToolCallMatcher`, one matcher per tool
surface — a `record.tool` record never answers an MCP call of the same name, nor
the reverse), one-to-one: by an exact
`tool_call_id` when the surface carries one (MCP `call_tool` and `record.tool` do
not; for an ADK tool it is the model's `function_call_id`, for an Agents SDK tool its
`call_id`, for a LangChain tool the `ToolCall` id, used only when the recorded call with that id has the same name and arguments); else by
tool name plus an order-insensitive hash of the arguments, earliest unconsumed
record first — so repeated identical calls get distinct recorded results in
recorded order. A record is never served twice. Anything else is **unmatched**.
A `record.tool` call is first bound to the function's signature with defaults
applied, so `f(1)`, `f(1, b=2)` and `f(a=1, b=2)` match the same record. The
matcher is indexed by name and argument hash, so a lookup does not scan the
capsule.

**An MCP record answers only calls on its own server** (experimental). The server is
the name it gave the session (`serverInfo.name` of the handshake or of a `tools/list`
answer; in records, `mcp.server_name`), the same for in-process and `nova mcp-proxy`
records. A name that only a call's result carries (a gateway passing on a server behind
it) does not replace the session's name; it is recorded when the session has none, and a
replay then has no name to compare. A call on a server with a name is served that
server's records, else records that name none; when only another server's record is left,
the call is **unmatched**. A server renamed between capture and replay is therefore
unmatched too. Two limits:

- **No name to compare** (the record says `unknown`, or the live session gave none): the
  call is matched on tool name and arguments, any server's record being a candidate, and
  `replay_contract.tool_calls_server_unchecked` counts these calls.
- **Order among candidates.** Records are written as calls finish and served as calls are
  made. Among the records a call may be served (same arguments, and a server name that
  fits as above) the earliest written one is served, so calls made in parallel to servers
  that share a name, or give none, can receive each other's results. Where such calls
  ran at the same time and were answered differently, the replay says so (experimental):
  each one is counted in `replay_contract.tool_calls_answer_uncertain`, the
  `served_call_identity` check is `null` and the verdict is not `faithful`. The served
  results and the exit code are not changed. The same holds for parallel calls with the
  same arguments to one server, and for `nova mcp-proxy` records. A record without both
  times counts as in flight with every record of the same tool and arguments.
- **Calls made one after the other, in another order** (experimental). The capture hook
  records in `extensions["io.novafabric.mcp_session"]` which connection a call was made
  on: `1` for the first `ClientSession` the process made. Replay numbers its sessions the
  same way. When a served record's number is not that of the live session, and a record
  the call may have been served, made on another connection, holds another result, the
  call is counted the same way. The recorded order, one connection asked repeatedly, and a
  new connection for each call made in the recorded order are not affected. A program that
  connects in another order than at capture and then calls in another order than it connected
  is reported too, also if each call got its own result. A record without the number (an earlier release, or one only `nova mcp-proxy`
  wrote) is counted so when, at the time of the call, another open session goes to a server of
  the same name (or both have none) and a record the call may have been served holds another
  result. The same holds when the served record has a number that is not the live session's and
  one of those records has none. This can also count a call that got its own result, also in a
  pool of sessions to one server.
- **Another server version** (experimental). When the live session reports another version
  (`serverInfo.version`) than the served record holds, and a record of the live version that
  the call may have been served holds another result, the call is counted the same way. This
  finds servers of one name that are connected to one after the other in another order, if
  they report different versions.
- **Not detected:** servers of one name, or of none, that report the same version and are
  connected to in another order than at capture, each called before the next is connected to
  (or in the order of connecting); the same when servers swap places behind an unchanged
  program. Replay then sees the recorded server names, connection numbers, tool names,
  arguments and call order, so nothing it compares differs from a faithful run, and the
  result of one server is served to the other. It can be seen only in what the program writes
  with it (checked as `file_effects`). Give the servers different names to rule this out.
  Also not detected: records without the number when the sessions are open one after the
  other and are opened in another order than at capture, and results that differ only in
  values masking hides. A capsule recorded before this release behind a gateway that names
  another server in its call results holds that other name, so those calls are unmatched.

**Arguments are compared after secret redaction** (ADR-0306 D12.3; `record.tool`
since slice 1, MCP since slice 4 — experimental, since v0.106.0). The capsule scanner
masks detected secrets as `[REDACTED:<rule>]` when it seals the capsule, so a
recorded argument can no longer equal the live one byte for byte. The matcher
therefore tries two hashes, in order: the **raw** hash (a record holding exactly
these arguments — every call an older replay matched still matches, and to the
same record), then the hash of both sides **after** the same ADR-0009 rule pack
has masked them. Two different secrets caught by one rule mask to the same value;
when no record holds the raw value, recorded order decides between them, and the
match is reported with `how: redacted-signature` in the event log. Raw digests are
computed in memory only; divergences and the event log carry the redacted digest.

<a id="masked-values"></a>
**What masking hides from a comparison** (works today). This applies to arguments, to tool results and to
model requests. Two different values that one rule masks compare as equal, because the capsule holds
neither: a changed password is not reported. From pack 0.14.0 this includes values that are no secret but
stand after a name, such as `secret=web-tls-1` changed to `secret=web-tls-2`. The replay result does not
count such places. To see them, search the capsule for `[REDACTED:`.

An older capsule is compared with the rules it was recorded with: `redaction-proof.json` states the version
of the rule pack, and the rules added since are left out of the comparison on both sides. An argument or a
result that such a capsule holds in clear is therefore still compared in full, with one exception. Some packs
also changed what an existing rule reads, the last one 0.15.5, and the older reading cannot be repeated: a
value that only the newer reading masks is masked on both sides, and a change of it is not reported.

- In a capsule of a release up to v0.122.0 (pack 0.9.0 or older) this concerns, for example, a URL password
  with an unescaped `/`, `?` or `#`, and an `access_token` parameter written with an index
  (`access_token[]=`), with percent-encoded letters or after a `;`.
- For packs 0.12.0 to 0.13.2 it also concerns `?auth=…` and the other credential parameters in such a
  spelling. No release has one of these packs: v0.122.0 has pack 0.9.0, and
  a capsule that states a later one below 0.15.5 is from a development build.
- For pack 0.14.0 and older it also concerns a provider key directly after an escape that ends in a letter
  or a digit, such as `%2FAKIA…`. Masked output (stdout) that differs from such a capsule is reported as not
  comparable, not as different.
- For packs 0.14.1 and 0.15.0 the same holds for a provider key or a `Bearer` token directly after another escape
  of a string, such as `\0AKIA…` or `\v`, or after a colour code written as `\033[0m`.
- For packs 0.14.0 to 0.15.1 the same holds for a value after a name and an arrow, `:=` or `==`
  (`:password => "…"`), and for one in a PHP dump.
- For packs 0.14.0 to 0.15.2 the same holds for the rest of a value whose start another rule masks
  (`password=<64 hex digits>-<rest>`), and for every pack up to 0.15.2 for the part of a `Bearer` token after a `:`.
- For packs 0.14.0 to 0.15.3 the same holds for a value joined to its name by `_` (`password_<hex>-<rest>`), and
  for every pack up to 0.15.3 for the AWS secret access key of a `{"name": …, "value": …}` pair.
  The `password-field` rule of pack 0.15.4 is left out for an older capsule, like every newer rule.
- For every pack up to 0.15.4 the same holds for a value with characters past ASCII, or written as `\uXXXX` or `\/`,
  after a name or under a password key in JSON text, and for a secret in a URL or a `Bearer` token written with
  `\/`.

A key of a known kind in a URL (`?token=ghp_…`, `https://user:ghp_…@host`) is named by its own rule on both sides
from pack 0.15.0 (works today). In an older capsule that holds the arguments, the two sides name it differently: a
mocked replay refuses the unchanged call as one *not with these arguments*. Capture the run again. A new capsule
still has this when the value goes on after the key with fewer than four letters or digits in a row (`?token=ghp_…/v2`), or with `@`:
the record keeps the rest, the replay hides it.

When a capsule from before pack 0.15.5 holds only a
digest, a rule masks something in the live arguments and no digest matches, the refused call says that the
arguments *could not be compared*, not that they are others. When an older capsule was redacted again later,
the newer version is the one its proof states, and an argument digest taken at capture may then not match.

**Divergence policy.** Under the default `fail` policy the replayed process
raises a named `ReplayDivergenceError` subclass (`replay/_errors.py`) at the call
that diverged, instead of fabricating a reply or reaching the network (except
`model_request_mismatch` and the kinds marked "after the run"):

| Divergence kind | When |
|---|---|
| `model_queue_exhausted` | more calls to an API surface than were recorded (`provider`, `surface`, `call_index`, `recorded_queue_length` reported) |
| `provider_mismatch` | the same, while another surface's recordings are unconsumed (e.g. a Chat Completions recording, replayed through the Responses API) |
| `order_mismatch` | a call reaches a different API surface than the recording did at that position (`surface`, `expected_surface`) |
| `unrecorded_model_call` | a model request the capsule holds no answer for ([which requests](#the-mocked-replay-contract-adr-0300-adr-0304)); strict replay refuses it and nothing reaches the network, `--permissive` sends it, prints it and counts it |
| `unhooked_library` | a hooked library that could not be imported when the replay started was imported later ([a library that arrives late](#the-mocked-replay-contract-adr-0300-adr-0304)); the import is refused, `--permissive` allows it and reports it |
| `wire_request_mismatch` | a request to a registry model host differs from the generic-wire record at the head of its queue: another method, `gen_ai.system`, path or canonical query/body (ADR-0324; names method, system and path, never the request text); strict replay refuses it and nothing reaches the network, `--permissive` runs it live and counts it |
| `adapter_run_count_mismatch` | an adapter capsule's re-run made more or fewer adapter runs than the capsule recorded (`replay_contract.adapter_runs_expected` / `adapter_runs_observed`) |
| `unsupported_surface` | `chat.completions.parse`, `responses.parse`, legacy completions, Anthropic `beta.messages`, `messages.stream()` when the capsule recorded no `messages.stream()` call, `with_raw_response` / `with_streaming_response` |
| `malformed_recorded_response` | a recorded tool-call entry has no `name` |
| `stream_mismatch` | a call asks for a stream where the record says the response was not one, or for one response where a stream was recorded (experimental; OpenAI, Responses, Anthropic and Ollama); under `--permissive` it is served as asked. A record made before capture said "not streamed" is served as asked and reads `not_compared` |
| `model_request_mismatch` | a served call sends another model or other messages than the record answering it (experimental; [what is compared](#changed-model-requests-experimental)). It is **not raised**: the recorded response is served, and the replay ends `failure`. `--allow-request-changes` turns it off; under `--permissive` it is listed and the status stays |
| `recorded_error_unreconstructable` | the recorded call failed, and replay cannot raise that failure faithfully (`error_type`, `reason` reported); under `--permissive` a `ReplayRecordedModelError` stand-in with the recorded type and message is raised instead |
| `tool_call_unmatched` | an MCP `call_tool` or `record.tool` call with no unconsumed recorded result, or an MCP `tools/call` sent with `send_request` (or, in the 2.x SDK, `request`) instead of `call_tool` (never served: capture records `call_tool` only) — **the live tool is not run** |
| `tool_result_not_servable` | a `record.tool` call matched a record whose result cannot be served, or has an argument that is not JSON-representable; `reason` names the cause (payloads not recorded, tuple/object result, size cap, the parameter) — **the function body is not run**. Counted as a tool divergence |
| `undeclared_tool_refused` | `--refuse-undeclared` only (experimental): a recorded model reply asks for a function the capsule holds no result for. The reply is not served, so **that function never runs**; the replay ends `status: aborted`, `error.type: UndeclaredToolRefused`, exit 2 ([undeclared functions](#undeclared-functions-experimental)) |
| `override_unenforceable` | `--permissive` only (a strict replay refuses to start instead): a `replay.yaml` `allow: false` override names a tool recorded on a transport replay cannot intercept, so it ran live (`tool_name`, `transports` reported; experimental, ADR-0306) |
| `model_calls_unconsumed` / `tool_calls_unconsumed` | (after the run) recorded responses that were never requested |
| `dispatcher_install_failed`, `multiple_interpreters` | the dispatcher could not be installed (the process is stopped, exit 86, before the workload runs), or several Python processes each consumed the queue |
| `unserved_network` | (after the run; strict only) an observed process of the replayed tree — the replayed process or a Python child that reported in, such as an MCP stdio server — attempted an IPv4/IPv6 connection to a destination other than loopback (`connections`, `connections_children`, `destinations` reported). Served surfaces answer in-process and never open a socket, so such an attempt reached, or tried to reach, a live service the capsule does not answer: a model provider replay does not know, a raw-HTTP tool, a package-index version check. A connection native code opens itself (`grpcio`) is not seen and raises no divergence. Not blocked — observed (`--hermetic`, experimental, Linux, blocks); works today, new in v0.109.0 |
| `hub_lookup_unserved` | **new, experimental.** A `huggingface_hub` client with an explicit provider asked the Hugging Face Hub which provider serves the model (an anonymous `GET /api/models/<id>`; `provider`, `host`, `path` reported), in a replay of a capsule that recorded a Hugging Face model call. Capture records no Hub lookups, so no answer exists: strict replay refuses it before any connection is opened (the workload sees an error), and then also reports `model_calls_unconsumed` for the recorded call that never happened; `--permissive` lets it run live and reports it. Only `httpx`/`httpx2` clients are covered |

Any divergence makes the result `status: failure` with `error.type:
ReplayDivergence` and a `divergence_reason` — even when the workload caught the
exception and exited 0, because the engine reads the dispatchers' event log, not
just the exit code. `--permissive` (`ReplayFlags(permissive=True)`) switches to
the `warn` policy: an exhausted queue serves an empty reply with a warning (the
pre-ADR-0300 behaviour), unsupported model surfaces run live, and every
divergence is still recorded. An unmatched intercepted tool call — MCP or
`record.tool`, or a `record.tool` call whose record cannot be served — runs live
under `--permissive` **only** when the operator's ladder flag permits its
`mutation_class` (`none` always; `--allow-readonly`, `--allow-mutating`,
`--allow-external-side-effects`, `--allow-unknown-mutation` for the others,
ADR-0012); otherwise it is refused (`tool_calls_refused`). For `record.tool`
the class comes from the decorator in the workload's code, for an ADK tool from
the tool plugin's declaration, for an Agents SDK or LangChain tool from its `wrap_tools`
declaration (also the workload's code); an MCP call is
always `unknown`, so it needs `--allow-unknown-mutation`. The class a capsule
records is never used to permit anything. *(Changed in v0.105.0, ADR-0306 Q3:
before, `--permissive` alone ran every unmatched MCP call live.)* `intervention`
always uses `warn` and installs no tool dispatcher, because a counterfactual is
expected to diverge; a model call with no recorded answer (an exhausted queue
included) is still refused there unless `--permissive`.

**Tool-result echo check** (ADR-0306 D10, slice 4 — **experimental**,
since v0.106.0). A function the workload runs for the model without declaring it is
not intercepted, but its result reaches the model as the `role: "tool"` message
(Chat Completions), `function_call_output` item (Responses API) or `tool_result`
block (Anthropic Messages) of the next
request, and the capsule recorded that request. For every served call, the
dispatcher pairs each tool result the replayed request sends back with the one
recorded at the same position, by `tool_call_id`, and compares digests taken
after secret redaction (a secret the scanner masked in the capsule compares equal
to the raw value). Each id is checked once, at the first request that carries it.
A difference — or a result recorded there that the replay no longer sends — is a
`tool_result_echo_mismatch`: the answers served after it were recorded for a
different question. The check is **report-only** (owner decision, open question
10): mismatches are listed under `replay_contract.tool_result_echo`, never in
`divergences`, and the echo check itself fails nothing. The request that carries
the other result is a [changed model request](#changed-model-requests-experimental),
which fails a strict replay unless `--allow-request-changes` is passed. When the capsule kept no request messages
(for the Responses API, every capsule captured before its `input` was recorded)
the result is `not_checked`, never `matched`. No value is written — only ids, positions and
counts.

**`replay.yaml` `tool_overrides` (experimental, ADR-0306 slice 2).** The engine
resolves the capsule's `replay.yaml` (`replay/_policy.py:PolicyEvaluator`) into a
per-tool table and hands it to the replayed process
(`NOVAFABRIC_REPLAY_TOOL_POLICY_PATH`); `MockToolDispatcher` applies it on every
intercepted tool surface through the same function `--dry-run` uses
(`_policy.decide_intercepted`). Because `replay.yaml` ships inside the capsule,
a **restriction** from it is trusted and a **permission** is not:

| Override | Recorded call, intercepted surface | Unmatched call, intercepted surface | Tool recorded on a surface replay does not intercept |
|---|---|---|---|
| none | served | refused (strict); live under `--permissive` only with the ladder flag | runs live, reported |
| `allow: false` | served (serving is not re-execution) | refused, **even under `--permissive`** | a strict replay **refuses to start** (`ToolOverrideUnenforceable`, exit 3); `--permissive` starts, the tool runs live, and an `override_unenforceable` divergence is reported |
| `allow: true` | re-executed live **only** with the operator's ladder flag for its class (MCP: `--allow-unknown-mutation`); otherwise served and reported `override_not_honoured`. The record is consumed either way | same gate | runs live anyway |

`intervention` intercepts no tool, so any `allow: false` makes a strict one refuse to
start, and `--dry-run` lists the recorded calls it would run as `[LIVE]`.

In `mocked`, an override naming a tool the capsule never recorded is reported
`override_unused`. While an `allow: false` override is in force, a failed
dispatcher install stops the replayed process (exit 86) even under
`--permissive`, since nothing else could hold it. `--dry-run` prints the same
decision for every recorded call (`[MOCK (never live)]`,
`[MOCK (override not honoured: needs --allow-…)]`, `[LIVE (override honoured)]`)
and a `Tool overrides (replay.yaml)` table; a test runs the dry run and the real
replay for every override × surface × ladder flag × `--permissive` combination
and requires them to agree
(`tests/replay/test_tool_overrides_enforced_e2e.py::test_dry_run_report_equals_replayed_behaviour`).
The `mutation_class` field a `ToolOverride` may carry is informational and never
used to permit anything.

**What the result reports** (`replay_result.yaml`, additive and optional):

| Field | Meaning |
|---|---|
| `model_calls_mocked` / `model_calls_available` | recorded responses actually served / servable |
| `model_calls_unmatched` | calls with no recorded answer (including refused unsupported surfaces) |
| `model_calls_not_servable` | recorded model calls no served surface can serve (ADR-0319): non-zero only on an aborted strict replay (`ModelSurfaceNotServable`), on a `ReplayContentWithheld` refusal, or under `--permissive`, where `replay_contract.model_calls_not_servable_by_system` gives `{count, hosts}` per `gen_ai.system` |
| `tool_calls_mocked` / `tool_calls_available` / `tool_calls_recorded` | tool results served / tool results servable (MCP and servable `record.tool` and ADK records) / every recorded tool call |
| `tool_calls_live` / `tool_calls_unmatched` | intercepted calls run live (`--permissive`, or an honoured `allow: true` override) / intercepted calls with no servable recorded result |
| `queues_fully_consumed` | every servable recording was requested |
| `divergence_reason` | the first divergence, plus a count of the others |
| `replay_contract` | policy, intercepted surfaces, `dispatcher_installed`, `model_calls_live`, `model_calls_blocked` (let through by `--permissive` where nothing could be sent: `--hermetic` on Landlock; absent when zero), `model_errors_replayed` (recorded SDK errors raised again; they are also counted in `model_calls_mocked`), unconsumed counts, `tool_calls_not_interceptable`, `tool_calls_refused` (intercepted calls `--permissive` did not run: no ladder flag permitted their class, or an `allow: false` override), `tool_calls_by_surface` (`recorded`, `available`, `mocked`, `live`, `refused`, `unmatched`, `covered`, `unconsumed` per tool surface), `model_calls_covered` / `tool_calls_covered` (records consumed by a served nested `record.tool` boundary, slice 4), the network observation below, and the divergence list |
| `replay_contract.tool_result_echo` | the D10 echo check (slice 4, experimental, since v0.106.0): `policy: report-only`, `matched`, `mismatched`, `not_checked` with `not_checked_reasons`, and up to 50 `mismatches` (`kind: tool_result_echo_mismatch`, `tool_call_id`, `surface`, `call_index`, `reason`) — never a divergence |
| `replay_contract.tool_overrides` | only when `replay.yaml` has overrides: one `{tool_name, decision, honoured, reason, rationale?}` per override; `reason` starts with `override_unused`, `override_unenforceable` or `override_not_honoured` when it is not honoured (experimental, ADR-0306) |
| `replay_contract.network_connections_live` / `network_destinations` | IPv4/IPv6 connection **attempts** the replayed Python process made: every `socket.connect` / `connect_ex` call (`replay/_dispatcher.py:NetworkObserver`), counted before the call whatever its outcome (a refused or unreachable attempt counts too), with the distinct `host:port` destinations (first 20). **Observed, never blocked** by the observer (ADR-0304; `--hermetic` does block); `network_observed: false` means nothing was observed, not that nothing happened. After 10,000 connections the count stops and `network_connections_capped: true` marks it as a lower bound. `network_observation_scope: python-process` (ADR-0319) says what this covers: the replayed Python process and its Python children -- those that inherit the replay environment load the replay dispatcher through the generated `sitecustomize.py`; those whose environment drops it (an MCP stdio client starts its server with an allowlisted environment) get a standard-library-only observer that reports their sockets and children and serves nothing (`replay/_child_observer.py`, works today, new in v0.109.0); never a non-Python child. **Not seen:** a connection that native code opens itself, without Python's `socket` module — `grpcio`, or `uvloop`'s own TCP connect (what `asyncio.open_connection` and `httpx.AsyncClient` use when the event loop is `uvloop`), or another native extension — and Unix sockets (AF_UNIX) and DNS lookups. Also counted (**experimental**, new): an IPv4/IPv6 datagram sent with `sendto` / `sendmsg` and no `connect`, and a `connect` or datagram on a `_socket.socket` used directly, read from CPython's audit events (`SocketPathObserver`), once per socket and destination, so a UDP model request now counts as a live connection (and past loopback is `unserved_network`). `network_call_surface: python-inet-connect` names the connect calls. What is not seen adds nothing to this count. Where the replay knows of such a gap it names it in `network_observation_gaps` and the fidelity verdict is not `faithful`. On Linux, loading any other compiled library that can open connections also makes the coverage `partial` (see `network_observation_coverage` below); elsewhere a compiled module it does not know does the same, as does a library opened by path, since what it imports cannot be read there; `launched_process_observed: false` says the launched program itself was not observed, so `network_observation_coverage` is `partial` even when a Python child of it reported in, and the verdict is not `faithful`; `--hermetic` (experimental, Linux) runs the replay without network access (see [Hermetic replay](#hermetic-replay---hermetic-experimental-adr-0322) for what each backend blocks). `aiohttp` on `uvloop` is counted. A command that is not Python is not observed itself: only the Python processes it starts with the replay environment report in, and when none does, `network_observed` is `false`. A zero count never shows that nothing reached the network. `network_connections_live_children` is the part made by child processes |
| `replay_contract.network_connect_outcomes` | per destination (first 20, first-seen order) `{destination, attempts, outcomes}`: the attempts counted above and how each ended (works today, new in v0.109.0): `ok` (`connect` returned, `connect_ex` returned 0), `in_progress` (a non-blocking connect was started, as `asyncio` and `anyio` do; whether it completed is not observed), `timeout`, `error` (any other exception), `unknown` (the process ended inside the call), or the errno name (`ENETUNREACH`, `ECONNREFUSED`, …). The outcomes sum to `attempts`. Absent when no attempt was observed. Only Python socket calls are seen. A syscall tracer (`strace -f -e connect`) counts more, for example the datagram `connect()` calls glibc's `getaddrinfo` makes to order a host's addresses (RFC 6724; no packet is sent, each is followed by an `AF_UNSPEC` disconnect): a host with four IPv4 and four IPv6 addresses adds eight. Report-only, like the count |
| `replay_contract.network_connections_unserved` / `network_destinations_unserved` / `unserved_network_policy` | the attempts above to a destination other than loopback (127.0.0.0/8, `::1`, `::ffff:127.x`, `0.0.0.0`/`::`, `localhost` and `*.localhost`; any other name counts, whatever it resolves to), with their distinct `host:port` (first 20). Past the 10,000-event cap the first such attempt of each process is still logged, so the cap never hides one. `unserved_network_policy` is `divergence` in a strict replay — any such attempt is the divergence `unserved_network` and the replay fails — and `reported` under `--permissive`, which only counts them. Loopback connections are never unserved (they stay in `network_connections_live`, and the fidelity verdict's `live_calls` check still reports them). Unix sockets (AF_UNIX) are not counted at all, so they appear in neither. Works today, new in v0.109.0 (behaviour change: before, a strict replay only counted these) |
| `replay_contract.side_requests_unserved` / `side_requests_unserved_not_listed` | **experimental**, additive, absent when empty. Requests a client library made in the background that a mocked replay answered itself instead of sending: today the anonymous `GET /api/agent-harnesses` a `huggingface_hub` 2.x client makes (answered `404`, no connection opened, under both policies). One `{method, host, path, status, count}` per distinct request (first 20; the rest counted in `side_requests_unserved_not_listed`). **Informational**: never a divergence, the replay status is unchanged |
| `replay_contract.network_observation_coverage` / `child_processes_network_observed` / `child_processes_unobserved` | whether the processes of the tree reported in (ADR-0319, works today, new in v0.109.0). This is process coverage, not connection coverage: it never says that every connection was seen. `child_processes_network_observed` children reported their own connections; `child_processes_unobserved` (= spawned − observed) did not -- non-Python programs (`bash`, `curl`, `ssh`, `git`), Python started with `-I`/`-E`, or a child started through `os.posix_spawn`/`os.execve` with an explicit environment. `network_observation_coverage` is `complete` when no started child is unobserved (the capsule's own command, when it is not Python, is not counted among them), `partial` when one is (then `network_connections_live` is a **lower bound** and `nova replay` says so), `none` when no observer was installed. An unobserved child makes the fidelity verdict `diverged` (`live_calls`); an observed one does not by itself. `network_observation_coverage` is also `partial` when an observed process may have used a native transport -- see `network_observation_gaps` below. <a id="unlisted-compiled-libraries"></a>**Compiled libraries in no list** (**experimental**): on Linux it is `partial` too when an observed Python process loaded any other compiled library that can open connections, such as `pyarrow`, `duckdb`, `psycopg`'s `libpq` or a library opened with `ctypes`. Replay reads the symbol table of each library the process mapped and looks for an import of `connect`, `sendto`, `sendmsg` or `sendmmsg`; a library built by Go, or one whose symbol table cannot be read, counts as able to connect. This says what the library *can* do, not that it did: a workload that only reads a local Parquet file with `pyarrow` is `partial` as well. The reason of the check `network_coverage` names the package, never its path; `network_observation_gaps` lists only its own closed set. Not reported: the C library, the interpreter and the standard library's modules, OpenSSL, `cryptography`, X11 (which Pillow loads), `libuuid` and Berkeley DB. The libraries are looked at again before `os._exit`. **Not seen:** a library that makes its system calls without the C library (other than Go's), `connect` taken from the C library through `cffi`, and a library that another library loaded on its own in a process that is killed, or that leaves through `posix._exit` or an `os._exit` taken before the replay started. **On macOS and other systems** what a compiled library imports cannot be read. There the coverage is `partial`, with that reason, when an observed Python process loads compiled code it does not know, whether or not that code can connect: a compiled module, imported or loaded from its file, that is neither part of the standard library nor installed under a name on a short list (those above, and the parsers, serialisers and compressors the replay loads itself: `aiohttp`, `frozenlist`, `multidict`, `propcache`, `yarl`, `jiter`, `pydantic_core`, `rpds`, `watchfiles`, `yaml`, `cffi`, `brotli`, `zstandard`, `backports.zstd`); or a library that `ctypes` or `cffi` opens by a path with a directory in it, from an installed package not on that list or from outside the system's library directories (`/usr/lib`, `/usr/lib64`, `/lib`, `/lib64`, `/System`, and the Windows directory on Windows). So a replay of a pure Python workload can read `faithful`, and one that imports `numpy` or `pyarrow` cannot. **Not seen there:** a library that a compiled module loads on its own; one that `ctypes` or `cffi` opens by a name with no directory in it, which the system's loader finds; one opened from a system library directory, `libcurl` among them; and one opened through the `ffi` object that a compiled module of a known-quiet package built itself. `--hermetic` is not available there either. **With `partial` or `none` the fidelity verdict is never `faithful`** (experimental): it is `not_compared`, with the check `network_coverage`, or `diverged` when something differs |
| `replay_contract.network_name_lookups` | **experimental**, additive, absent when there was none. Name lookups the observed Python processes made through the `socket` module (`getaddrinfo`, `gethostbyname`, `gethostbyaddr`, `getnameinfo`), at most 1,000 per process. A name server may have been asked, so `nova replay` says so; the names are not recorded, and literal addresses and the local host are not counted. A lookup is not a connection and not a gap, and does not change the verdict. Lookups native code makes itself (c-ares, a libc call in an extension) are not seen |
| `replay_contract.network_observation_gaps` | **experimental**, additive, absent when empty. The native transports (`grpc` = `grpcio`, `uvloop`, `curl_cffi`, `primp`, `pycurl`, `pyreqwest`, `rnet`, `smithy_http.aio.crt`, `wreq`, `impit`, `httpr`, `tls_client`, and the native model runtimes `baml_py` and `tensorzero`) an observed process may have used, and `unix_socket` when it made an AF_UNIX connection or sent a datagram to an AF_UNIX address (a local proxy can forward to a provider; the connection is not an IP destination, so it is named, not counted). They are not seen by the connect observer, so `network_connections_live` is a lower bound for that run. **Used or loaded:** `grpc` and `uvloop` are often imported and never used (`google.api_core` imports `grpc`), so they are named when the process *uses* them: when it opens a `grpc` channel (sync or `asyncio`), or asks a `uvloop` loop for a connection, a datagram endpoint, a name lookup or a child process. Importing them, running a `grpc` server (a server with xDS on also asks its control plane, which is not reported), or running a `uvloop` loop whose calls are all served from the capsule is not a gap. If the use cannot be watched (another release layout, or a module loaded before the replay's hooks) they are named when loaded. Every other transport in the list is named as soon as it is loaded, used or not: the observer sees the import (or the module already in `sys.modules`, or one present at interpreter exit), never a connection. A process that leaves through `os._exit` before importing it is not seen. `nova replay` prints the gap next to the fidelity verdict. `--hermetic` blocks native transports too, because the sandbox is kernel-level (works today, tested with a loopback oracle on both the `bwrap` and Landlock backends). NovaFabric's own capture, OTel exporter and client modules load none of these transports, so a gap names the workload's own transport, never ours (works today, tested). **The fidelity verdict of such a run is never `faithful`** (**experimental**, as for any `partial` coverage): it is `not_compared`, with the reason, and `nova replay --require-faithful` exits 4. `model_calls_live` is unchanged by it |
| `replay_contract.child_processes_spawned` / `child_processes_argv0` | processes the replayed Python process started (ADR-0319, `replay/_process_observer.py:ProcessObserver`, a CPython audit hook on `subprocess.Popen`, `os.system`, `os.posix_spawn`, `os.fork`/`os.forkpty` and `os.exec`), with the distinct program basenames (first 10; never arguments or environment). Their file activity is **not observed**; their network activity is observed when they report in (row below), and `nova replay` warns about those that did not. Report-only: never a divergence. `child_processes_observed: false` means the hook was not installed (e.g. a non-Python command); `child_processes_capped: true` marks a lower bound after 10,000. A process started from C code that bypasses these calls is not seen. `multiprocessing` with the `spawn` or `forkserver` start method (and `loky`) starts its workers and helpers that way: their connections are counted when they report in, but they are counted neither as spawned nor as observed children. A started system `uname` that meets the probe rule (below, under what `faithful` covers) is counted in the optional `child_processes_read_only_probes` instead of here |
| `intervention` | for `--mode intervention`: the spec, `matched_event_index`, the check outcomes, `downstream_reexecuted` (and `downstream_not_reexecuted_reason`), and `substitution_delivered_to_workload` with a `substitution_note` when it is `false`; **experimental**, when the command was re-run: `model_calls_live`, `model_calls_refused`, `replay_observed` (the launched process reported that its observers were installed, and the event log is complete) and `model_call_messages` (first 20), `network_connection_observed` and `child_process_unobserved` (yes/no) |
| `fidelity` | `mocked` only, **experimental** (ADR-0321): outcome equivalence with the recorded run — `verdict` (`faithful`, `diverged`, `failed`, `not_compared`), the optional `recorded_call_substitution_exercised` (see [below](#fidelity-verdict-adr-0321-experimental)), `normalization` (the volatile-token rule set the normalised checks used: `volatile-ids/1`; `none` when nothing was compared), and one `{name, equal, recorded, replayed, note?, normalizer?, differences?, advisory?}` per check; see [Fidelity verdict](#fidelity-verdict-adr-0321-experimental) |
| `replay_capsule_ref` | `mocked` only (ADR-0321): `capsule.yaml`, the replay capsule beside the result, for `nova diff` |
| `capsule_seal` | every mode, **experimental** (ADR-0332): `{state, reason?}` — see [The seal check](#the-seal-check-experimental) |

`nova replay` prints the served counts (and how many were raised as recorded
errors — or, under `--permissive`, `N of M recorded served … K NOT servable
(<system>: n (<hosts>))` when some recorded calls could not be served), the
tool-result echo counts when any tool result was checked, the live
network `connect` attempts, or that the network was not observed (and, when a child process was not observed, that the count is a lower bound), the child processes started and how many were not observed, the `hermetic:` line under `--hermetic`, and the
divergence reason under the
"Replay written" line, a warning when an intervention's substitution did not
reach the re-executed workload, and, for `mocked`, the fidelity verdict with the
checks that differ and the required checks that could not be compared
(`fidelity: diverged — differs: stdout_normalized_sha256`), and the files that
differ from the recording.

**Exit codes** (`cli/replay.py:replay_cmd`):

| Code | Meaning |
|---|---|
| `0` | the replay succeeded, or a `--dry-run` that the real run would not refuse |
| `1` | the replay failed or was aborted: `CapsuleSealInvalid` (`mocked` and `intervention`), `CapsuleNotReplayable`, `ModelSurfaceNotServable`, `ToolSurfaceNotServed` or `ReplayContentWithheld` (all also under `--dry-run`), a divergence under the fail-closed default (even when the workload itself exited 0), a launch error or timeout |
| `2` | `--environment` did not match the capsule's recorded environment |
| `3` | `mocked` or `intervention` refused to start (also under `--dry-run`): a `replay.yaml` `allow: false` override cannot be enforced, because it names a tool recorded on a transport `mocked` cannot intercept, or because `intervention` intercepts no tool (`status: aborted`, `error.type: ToolOverrideUnenforceable`; experimental, ADR-0306) |
| `4` | `--require-faithful` (`mocked` only, experimental, ADR-0321): the fidelity verdict is not `faithful`, which includes every run whose `network_observation_coverage` is not `complete`. It replaces the code the replay would otherwise exit with; a faithful replay exits `0` under the flag even when the replayed command failed as it did at capture. A replay refused before it ran keeps its refusal code |
| `5` | `--hermetic` could not set up a sandbox (`error.type: HermeticUnavailable`, also under `--dry-run`; experimental, ADR-0322; see [Hermetic replay](#hermetic-replay---hermetic-experimental-adr-0322)) |
| `N` | `mocked` / `intervention`: the replayed command's own non-zero exit code, including `86` when the dispatcher could not be installed |

### The seal check (experimental)

Before anything is served or run, replay checks the capsule's NovaSeal seal with
the verification `nova verify` applies to it (signature, content binding, capsule
id), against the configured NovaSeal profile as `nova verify` does (ADR-0332): a
`ca_bundle` in `novaseal.yaml` pins the signer, without one the signer is
self-asserted, and a config that cannot be loaded leaves the seal unverified. The result holds `capsule_seal: {state,
reason?}` and `nova replay` prints it.

| `state` | What happens |
|---|---|
| `verified` | the replay proceeds. A `reason` says what the seal does not cover: `unbound_files` (a file replay reads was added after sealing; `nova verify` reports such a file and does not fail on it) or `no_evidence_digests` (a seal that signs the manifest only) |
| `unsealed` | the capsule has no `.seal`, and nothing here shows that one was removed without a record: the replay proceeds, and what it replayed is an unauthenticated record. While `novaseal.yaml` [cannot be used](../novaseal-configuration.md#when-the-config-does-not-load), `mocked` and `intervention` refuse it as `invalid` (`seal_config_unusable`), also when it was never sealed: a removed seal cannot be ruled out |
| `invalid` | the capsule has a `.seal` that does not verify, or its seal was [removed without a record](sealing-and-verification.md#a-removed-seal) (`seal_removed`): `mocked` and `intervention` **refuse** it, `status: aborted`, `error.type: CapsuleSealInvalid` naming the reason code, exit `1` (also under `--dry-run`); `mocked` records `fidelity.verdict: failed`. `forensic`, `semantic` and `exact` run and report the state; their exit code is unchanged |

There is no flag to override a refusal; `nova verify <capsule>` shows the details.
A sealed capsule edited on purpose — including its `replay.yaml` — has to be
sealed again. Deleting `.seal/` is not a way around the refusal: where the seal log
on this host holds the run, the capsule is `invalid` (`seal_removed`), and `nova verify`
calls it [tampered](sealing-and-verification.md#a-removed-seal). It reads as `unsealed`
only where the log does not show the run (no log here, a log in Postgres, one that
cannot be read, or a seal made by a release that did not log the run id). A seal removed by
[`nova redact --force-unseal`](../cli-reference.md#nova-redact-capsule), which records the
removal, reads as `unsealed`. `nova evidence attest-replay` signs nothing for a refused capsule.
The capsule checks (`forensic`, `exact`, `semantic`) serve nothing, so they
report the state and refuse nothing. `nova evidence attest-replay` signs nothing
for a capsule whose seal does not verify, in any mode. The dashboard replay
routes and `POST /v0/replays` return the same result, `capsule_seal` included.
On the multi-user server, `POST /v0/replays` with mode `mocked` is off by default,
because it runs the capsule's command on the server host
([server admin guide](../ops/server-admin-guide.md#replays-that-run-the-capsules-command));
`forensic` and `dry_run` run nothing.

### Fidelity verdict (ADR-0321, experimental)

`status` says how the replayed **process** ended, as before: `success` when it
exited 0 and nothing diverged under the fail-closed policy. It does not say
whether the replay **reproduced** the recorded run — a replay that repeated a
file write or reached a live service can exit 0, and a faithful replay of a run
that failed exits non-zero. The `fidelity` block answers that second question
(`replay/_fidelity.py:compute_fidelity`). Each check compares the replay with
what the capsule recorded:

| Check | Recorded | Replayed |
|---|---|---|
| `exit_code` | `capsule.yaml: exit_code` | the replayed command's exit code |
| `stdout_normalized_sha256` | `sha256:` of `outputs/stdout.txt` after the volatile-token rule set (below) | the replayed stdout, as the replay capsule stores it, after the same rule set |
| `stdout_sha256` / `stderr_sha256` | `sha256:` of `outputs/stdout.txt` / `outputs/stderr.txt`, byte for byte | the replayed process's stream, as the replay capsule stores it — both **advisory** |
| `file_effects` | every file effect of the workload's Python process(es): files opened for writing, truncated, linked or connected to as SQLite databases, with their `sha256` when the run ended, and files renamed or removed (`file-effects.json`; with the local runner this includes Python children whose environment dropped the capture variables, such as an MCP stdio server, observed by a stdlib-only bootstrap that records their file effects only); `recorded` is the number of effects to compare | each effect, compared with what **the replayed processes** did to that path (a child that ended without reporting makes their effects unknown, so `not_compared`); `replayed` is the number compared. `finding` says which case it is: `matched`, `no_file_effects`, `differs` or `not_observed` (see [file effects](#file-effects) below). `differences` lists every state that differs (first 50) as `{path, recorded, replayed}`; `uncompared_files` counts effects not compared; `excluded` lists each path left out with the rule that excluded it |
| `file_writes_not_recorded` (advisory) | — the recording never had these effects | files the replayed process wrote (a report named after the run, corpus control S6b) or removed that the recording did not; `differences` lists them (first 50), `recorded: not written`; `null` when the replay's writes are unknown or the capsule has no usable record |
| `model_call_sequence` | every servable recorded model call, in order (`surface#n:model_call_id`), less records a served nested `record.tool` boundary covered | the records the dispatcher served, in the order served; `live:<surface>` for a call that ran live |
| `tool_call_sequence` | every recorded call on an intercepted tool surface, in order (`surface:tool_name:tool_call_id`), less covered records | the records served, in order; `…:live`, `…:refused`, `…:unmatched` for a call that was not (one entry per call: a divergence then a live run is `…:live`). Compared **per model turn** (`comparison: per-model-turn-multiset`, works today, new in v0.109.0). A turn is the tool calls between two consecutive model calls, which answer one model response. Within a turn the calls are a multiset, so parallel tool calls served in another order are equal, and the `note` says the order differed. Across turns the order is strict: a call in another turn is a difference (`note`: the first differing turn, 0 being before the first model call). Recorded turns come from the records' `started_at`. If a timestamp is missing or unreadable, or the recorded model calls did not start in recorded order (concurrent agents), the whole sequence is compared in strict order (`comparison: strict-order`, and the `note` says why). Up to v0.108.0 the comparison was always strict |
| `divergence` | `0` | the number of divergences (`note`: `divergence_reason`) |
| `live_calls` | `0` | calls not served from the capsule: `model_calls_live`, `model_calls_blocked`, `tool_calls_live`, `network_connections_live`, recorded tool calls on surfaces replay does not intercept, and `model_calls_not_servable` / `child_processes_unobserved` whenever the replay contract carries them. It covers only what replay can observe (see `network_connections_live` above). `null` when none was counted and an undeclared tool ran live or may have |
| `tool_result_echo` | results checked | results matched (the D10 echo check; `null` when nothing was checked) |
| `undeclared_tool_calls` (only when present, experimental) | `0` | the names of the tools a served model reply asked for that the capsule holds no result for; always `null`. When one ran live or may have, the verdict is not `faithful`; for structured output and an agent hand-off the check is **advisory** ([undeclared functions](#undeclared-functions-experimental)) |
| `observation` (required) | — | `equal: true` when the launched program is a Python interpreter or script the replay can hook **and** that process itself reported its dispatcher, network observer and child-process observer installed; otherwise `null`, with the reason in `note` (see [what `faithful` covers](#what-faithful-covers-the-supported-scope)) |
| `outcome_evidence` (required) | — | `equal: true` when something beyond the exit code was compared: recorded stdout that is not empty, a recorded file with non-empty content that was written again, or a served model or tool call; otherwise `null` |
| `network_coverage` (only when `network_observation_coverage` is not `complete`) | — | always `null`: a live call may have been made without being counted, so the verdict is not `faithful`; the note names the gap (**experimental**) |
| `recorded_calls_read` (only when a line of `model-calls.jsonl` or `tool-calls.jsonl` could not be read) | — | always `null`: the replay ran without that line, which may have been a recorded call, so the verdict is not `faithful`; the note names the file and the number of lines (**experimental**) |
| `served_call_identity` (only when served replies appear swapped between parallel model calls, or an MCP tool result may be another call's, experimental) | — | always `null`: see [changed model requests](#changed-model-requests-experimental) and the order rule for MCP records, so the verdict is not `faithful`; `note` names the calls |
| `stream_bytes` (required when present, experimental) | the number of streamed calls served | the number whose content and tool-call argument strings matched the recorded ones, piece by piece; `equal: false` when one differs, `null` when the capsule did not keep the pieces (an earlier version, or more than 20000 fragments) |
| `model_request_content` (required when a call was served, experimental; advisory under `--allow-request-changes`) | the number of served model requests compared with `gen_ai.request.model` / `gen_ai.request.messages` of the record answering them | the number that matched, including requests that differ in [time values only](#changed-model-requests-experimental); `equal: false` when one differs, `null` when one could not be compared and none differs; `note` names the differing calls and fields, never a message value |

**`recorded_call_substitution_exercised`** (optional key of the `fidelity` block, beside
`verdict`; **experimental**, new in v0.118.0). `true`: at least one recorded model call was
served or one recorded tool call was mocked in this replay. `false`: the launched process was
observed and no recorded call was served: a workload that recorded no call, or whose recorded
calls were not served. The key is **absent** when that is unknown: the launched process was
not observed (a non-Python command, `python -I`), the replay was refused before it ran or did
not complete, or the mode is not `mocked`. Absent is never `false`. It is coverage metadata,
**not a safety claim**: `true` does not say every call was substituted or that no live call
happened, and `false` does not say the replay was unsafe. It never changes the verdict, the
exit code or `--require-faithful` (a zero-call run that compared its stdout is still
`faithful`, and a run with an extra live call is still not), and `nova replay` prints one
extra line, `recorded calls: none were served ...`, only when it is `false`. It is not part of
the signed re-performance record, whose digest is unchanged.

#### Undeclared functions (experimental)

By default a tool the model asks for that the capsule holds no result for runs live
during a `mocked` replay (see `record.tool` above): a plain function, a framework's own
tool, or a provider's client-side tool such as Anthropic's `bash`. The replay is not
refused. When a served model reply names such a tool,
`replay_contract.tool_calls_undeclared` lists it with what is known, `nova replay` prints
it, and the verdict is not `faithful` if the tool ran live or may have (experimental):

| `outcome` | Printed as | When | Verdict |
|---|---|---|---|
| `ran_live` | `[LIVE] tool call (undeclared: NAME)` | a later model request sends back a result for that call, and replay served none: the workload ran the tool (or wrote the answer itself) | `not_compared` |
| `not_known` | `[LIVE?] tool call (undeclared: NAME)` | no result was sent back, or another recorded tool was served first and may be the same function under its own name | `not_compared` |
| `output_only` | a note | the request allowed only that one tool and no result was sent back, at capture neither: how structured output is asked for | not changed |
| `handoff` | a note | an OpenAI Agents SDK hand-off: the request offered `transfer_to_NAME`, and it was answered with the SDK's own `{"assistant": "NAME"}` | not changed |

The verdict comes from the fidelity check `undeclared_tool_calls`, whose note says what to do:
record the tool with `record.tool` or the framework's `wrap_tools`, **under the name the model
uses**, and capture again with `NOVA_CAPTURE_LEVEL=forensic` (a lower level keeps no tool
result to serve); or use `--refuse-undeclared` to stop before it runs. The check
`live_calls` is then `null`, not equal. A difference is still `diverged`, `status` and the
default exit code do not change, and `--require-faithful` exits `4`. An MCP tool the
client offers under a prefixed name (`server__tool`) was served, and is not listed. With a
single `_` or `-` between the two (`delete_user`, when the MCP tool `user` was served) the
name may as well be another tool's, so it is listed as `not_known` and the note names both.

**Limits.** A function the workload calls with no model reply naming it is **not seen**: a
replay that runs one can still read `faithful`, unless what it does is observed (a changed
file or output, a connection, a child process). A reply served by the generic wire layer is
read in the Chat Completions, Responses, Anthropic Messages and Gemini `generateContent`
shapes; a tool call in another provider's shape is not seen either. A function that is forced
(`tool_choice`, or Gemini's `functionCallingConfig`), runs, and returns nothing to the model,
at capture and during replay, reads as `output_only`: nothing in the capsule tells it from
structured output, which is asked for in the same way, so the replay can read `faithful` with
only the note. Record such a function with `record.tool`, or use `--refuse-undeclared`. A
function of your own named and answered exactly like a hand-off reads as `handoff`. Results stored by an earlier release
keep the verdict they recorded.

With `--refuse-undeclared` the replay
refuses that reply before it is served, so the workload never receives the call and the
function's body does not run. The replay ends `status: aborted` with `error.type:
UndeclaredToolRefused`, the divergence `undeclared_tool_refused` names the function, and
`nova replay` exits `2`. The check covers the OpenAI Chat Completions, OpenAI Responses and
Anthropic Messages SDKs, and applies whatever the divergence policy says: the flag is an
explicit refusal. It does not refuse a function the workload calls directly with no model
reply in between: the flag only sees calls the recorded model reply names. Nothing changes
without the flag.

#### Changed model requests (experimental)

Served responses are chosen by position, so a workload whose prompt changed
still gets every recorded response. Each served request is therefore compared
with the record answering it. A changed one is the divergence
`model_request_mismatch`: the response is still served, and the replay ends
`status: failure`, exit `1`, verdict `diverged`. The message names the first
differing call, the field, and where the difference is (message number, lengths,
first differing character; a changed model names both model ids). It never holds
prompt text.

If you changed a prompt or a model on purpose, pass `--allow-request-changes`:
the difference is then only reported (advisory check and a `warning:` line).

**Compared:** the model and the messages of OpenAI Chat Completions, the
Responses API (`instructions` and `input`), Anthropic Messages, Ollama
`/api/chat` and `/api/generate`, and Bedrock `Converse` / `ConverseStream`.
Both sides go through the capture serialisation and secret redaction
([with the rules the capsule was recorded with](#masked-values)), and fields
that are `null` or empty lists are ignored. A request served by the generic wire
layer counts as matched because that layer serves only a matching request.

**Not counted as a change**, because replay causes it: when an earlier reply is
sent back, only what replay serves of it is compared (text and tool calls, with
tool arguments parsed), so thinking and reasoning blocks, extra response fields
and the item ids of a Responses reply may differ.

**Not compared** (a change there is not detected): a value that a secret rule
[masked](#masked-values), also when it is no secret; tool definitions and sampling
parameters; Bedrock `system`; an Anthropic `system` added to a request whose
record holds none. A request that cannot be compared (inline media, except in
a Bedrock Converse request, which is compared by the media's type, size and
SHA-256; a capsule without request messages, a record a masker or a PII token rewrote at capture,
and every call served after a reply rewritten that way) makes the check `null`
unless another request differs, so the verdict is `not_compared`.

**Time values only** (a heuristic). Replay does not substitute the clock, so a
workload that puts the current date or time into a prompt sends another request
each time. A request whose messages differ only in text written like a date or a
time of day (`2026-12-19`, `2026-12-19T03:30:00Z`, `19 December 2026`,
`Saturday, December 19, 2026`, `9:30 PM`) is reported as
`request changed: time values only`: a note, not a divergence, and the verdict is
unchanged. It cannot tell the clock from an edit, so a date you changed in a
prompt yourself is noted the same way. Still changes: epoch numbers, a weekday or
month on its own, a date inside a hyphenated or underscored name
(`report-2026-12-19.csv`), a model id, and any other difference next to a date.

**Swapped replies of parallel calls** (experimental). Records are written as calls
finish, and a reply is served by that position, so calls made in parallel that
finished in another order than they were made get each other's replies. Replay
reports this only on positive evidence. All of these must hold:

- the sent request differs from the recorded request at its position;
- it is exactly the recorded model and messages of **another** record of the same
  queue;
- that call and the one at this position finished in the other order than they were
  made (by their recorded start times);
- the two records were answered differently.

It is then the divergence `model_request_mismatch`, also when the difference is in
dates alone, and the `served_call_identity` check is `null`. The response at the
position is still the one served. Under `--allow-request-changes` there is no
divergence, but the check is still `null`, so the verdict is not `faithful`. When
parallel calls with differing requests and replies are replayed with the same
requests, made in the same order, and their replies are swapped, at least one of
them meets these conditions.

**Exchanged requests.** The same divergence is reported, without regard to timing,
when requests were exchanged among positions: each was sent exactly the recorded
request of the next one, round to the first, and the records were not all answered
alike. This covers calls that finished in the order they were made and are made in
another order at replay, also when they differ only in dates. A loop whose dates
move on by one run is not such a ring, because its newest date is in no record.
Rings of more than 64 requests are not followed.

**Moved dates.** When a sent request differs from the record at its position in
dates or times only, nothing may say which call that reply belongs to. Where another
recorded request that is the same apart from dates and times was answered
differently, and the two calls finished in another order than they were made, the
`served_call_identity` check is `null` and the verdict is not `faithful`. One moved
date is enough; the other calls may send their recorded requests. No divergence is
reported and the note stays `request changed: time values only`. **Not detected:**
calls that finished in the order they were made and are made in another order at
replay, when a moved date leaves no ring of exchanged requests.

Calls that overlap but finish in the order they were made (one after another, a
stream left open until the next call, a prefetch loop) keep their replies and are
not reported: a run that asks for "today, yesterday, the day before" and is replayed
a day later is noted as time values only.

**Not detected.** The replay can read `faithful` although replies were swapped:

- under `--allow-request-changes`, when the request is no other record's exact request
  and differs in more than dates and times, for example parallel calls with different
  prompts that each name the current date: the request check lists the differences but
  does not decide the verdict (without the flag each one is `model_request_mismatch`;
  for requests that differ only in dates and times, see **Moved dates**);
- when a moved date makes a request read exactly like the record it is given;
- between two calls that finished in the order they were made, also when one request is
  exactly the other record's (a hedged request replayed on a later date);
- between calls that sent the same model and messages (tool definitions and
  sampling parameters are not compared);
- when the calls finished in the order they were made but the replayed program makes
  them in another order;
- when a record holds no start time or was rewritten at capture.

Two records were **answered differently** when anything replay serves from them
differs: the reply, its refusal, reasoning or other kept blocks, finish reason,
token counts, stream layout or recorded error. Ids the provider made up, timestamps
and timings are not counted.

**Reported as changes,** although the program did not change:

- A UUID, temporary path or epoch number the workload itself writes into a
  prompt. Nothing is masked (dates and times of day: see above).
- Model calls made in parallel that start in another order: each is served the
  response at its position, which may belong to the other call.
- A tool that runs live during replay and returns something else.
- A prompt built from a part of a reply that replay does not serve as it was:
  the `created` time (not recorded; replay serves `0`), the boundary between
  several text blocks of one reply (served joined), a field outside text and
  tool calls, or a printed dump of the whole response object.
- A streamed or concurrent call whose message list the workload changes before
  the call is recorded: the record holds the changed list.

The verdict, in this order:

| Verdict | When |
|---|---|
| `failed` | the replayed command did not run to completion: refused before it ran (`status: aborted`, no checks), timed out, could not be launched, or the replay dispatcher could not be installed |
| `diverged` | any computed check is unequal (the failing ones are named), except the advisory `stdout_sha256`, `stderr_sha256` and `file_writes_not_recorded`: reported with `advisory: true`, never in the verdict |
| `not_compared` | a required check — `exit_code`, `stdout_normalized_sha256`, `file_effects`, `observation`, `outcome_evidence`, `stream_bytes` when a streamed call was served, `network_coverage` when the network observation coverage is not `complete`, `recorded_calls_read` when a line of a recorded call stream could not be read, `served_call_identity` when present, `undeclared_tool_calls` when a tool the capsule holds no result for ran live or may have, and `model_request_content` when a model call was served (without `--allow-request-changes`) — could not be computed: the capsule did not record the exit code, stdout, the pieces of a served stream or a comparable request; it has no `file-effects.json`, or one that is unusable (incomplete, redacted, not matching its evidence digest); a recorded file effect was not compared; the launched process was not one replay observed; or nothing beyond the exit code was compared |
| `faithful` | every required comparison was made and passed within [the supported scope](#what-faithful-covers-the-supported-scope): every recorded file effect compared and matching (or a complete record listing none), no divergence, no live or unintercepted call that replay can observe, in a launched process replay observed, with something compared |

#### What `faithful` covers (the supported scope)

**Zero counted live calls is not evidence by itself** (experimental).
A count of zero is read only when replay has positive evidence that it observed
what it launched, and that it compared something:

- **The launched program is Python.** `command[0]` of the capsule, resolved as
  the replay runs it, is a Python (CPython or PyPy) executable, or a script whose
  `#!` line names one, and the interpreter was not started with `-I`, `-E` or
  `-S`, which skip the replay's hooks. A shell, `env`, `uv run`, a version
  manager's shell shim, or any other program that starts Python is **not**
  recognised — even when it `exec`s Python — because what it did itself was not
  observed. The one `sh` script recognised is the exact trampoline pip and uv
  write as a console script when the interpreter path is too long for `#!`
  (`#!/bin/sh`, then `'''exec' /path/to/python "$0" "$@"`, then `' '''`): it does
  nothing but start Python. Capture the interpreter or the script directly
  (`nova capture python agent.py`) to get a verdict.
- **That process reported in.** A Python *child* of the launched program
  reporting in is not the same thing.
- **Something beyond the exit code was compared** (`outcome_evidence`). A
  workload that prints nothing to stdout, leaves no file with content and makes
  no served call is `not_compared`. stderr is advisory and does not count, so a
  run that only logs to stderr, or only prints a traceback there, cannot be
  `faithful`. An empty file, a file absent in both runs and a database file are
  not compared content.

- **No tool the model asked for ran live** (`undeclared_tool_calls`, experimental):
  see [undeclared functions](#undeclared-functions-experimental), with its limits.
- **Every line of the recorded call streams was read** (`recorded_calls_read`,
  experimental). A mocked replay leaves out a line it cannot read and runs. That line
  may have been a call, so the verdict is then `not_compared`, or `diverged` when
  something differs. The other modes have no fidelity verdict and say it where they
  report: `exact` is not eligible, with the file and the number of lines in
  `exact_reasons`; `forensic`, `semantic` and `intervention` still run and name them
  in `env_warnings` (a semantic score then covers only the responses that could be read).
- **No served replies appear swapped between parallel model calls, and no served MCP
  tool result may be another call's** (`served_call_identity`, experimental). Otherwise the verdict is `not_compared`,
  or `diverged` when something differs. This is not a proof that each call got its own
  record: see [swapped replies](#changed-model-requests-experimental).
- **The network observation coverage is `complete`** (`network_coverage`,
  experimental). When a process of the tree did not report in, or used a
  transport the replay cannot see (`network_observation_gaps`), or loaded a
  [compiled library that can open connections](#unlisted-compiled-libraries), "no live call
  was counted" does not show that none was made. The verdict is then
  `not_compared`, or `diverged` when something differs. `complete` is still not
  proof that nothing was contacted. Results written before this rule keep the
  verdict they recorded: one that says `faithful` with `partial` coverage is
  shown in the dashboard with that coverage beside it and not as a pass, and a
  re-performance attestation of it is `not-compared`.

**An unchecked required comparison never passes** (experimental). Unknown is
not "not applicable": if any recorded file effect was not compared, or the
capsule holds no usable record of them, the verdict is `not_compared`, whatever
the other checks say. `nova replay --require-faithful` then exits `4`. The
verdict itself says this: a replay never records `faithful` with a required
comparison unchecked, with or without the flag. A result stored by an earlier
build is not rewritten. The dashboard's replay view shows such a `faithful` as
`not_compared`; the stored file and the replay workspace API return it as
written.

**A file the replay opened and left as it found it is not compared**
(experimental). Replay runs where the capture's files still are. A replay that
opens a leftover for append and writes nothing, or fails to create it
exclusively (mode `x`) because it is there, has reproduced nothing: the file's
identity, size and modification time are read before the replayed command
starts, and a file whose signature is unchanged is `not_compared`. A change of
mode or owner alone is not a write. An open that truncates or creates the file
(`w`, `O_TRUNC`) is a write whatever the signature says: a copy that keeps the
source's times over a leftover leaves them as they were.

`faithful` then means: the checks above that could be computed are equal, and
replay counted no live call. It does **not** mean that nothing else ran or was
contacted: see [what a mocked replay and a re-run reach](#what-a-mocked-replay-and-a-re-run-reach).
Not counted: connections native code opens itself, Unix sockets (named as a gap) and DNS lookups
(`replay_contract.network_call_surface: python-inet-connect` names what is
counted); a tool on a surface replay does not intercept that leaves no trace in a
compared output; file writes of non-Python code; prompts (advisory only); MCP
session set-up, which runs live against a real server, and an MCP message
written to the transport directly or sent by a client other than the Python SDK's
session. Replay does not enforce offline execution (`--hermetic`, experimental,
Linux, blocks the network), and no independent party has evaluated these claims.

The verdict of a result written by an earlier release is not recomputed: a result
with no `observation` check was judged without this evidence.

**What this means for existing capsules and workloads** (the verdict is
computed at replay time; stored results are not rewritten). These replays now
read `not_compared` and `--require-faithful` exits `4` for them, although the
replay itself runs as before:

- a capsule with no `file-effects.json`: captured before file effects were
  recorded, captured through an SDK adapter, a non-Python workload, or a
  container or batch runner. To get a verdict, capture again with
  `nova capture` and the local runner;
- a workload whose **served tool** wrote a file. A tool answered from the capsule does not run,
  so its write does not happen again and nothing compares
  the file. This covers MCP servers, `record.tool` functions, framework tools
  and sub-agents run as tools, when they write in an observed Python process;
- a replay that skipped, or did not reach, a recorded write, rename or removal,
  or opened a recorded file without changing it;
- a run that **wrote a file and then deleted it**, under any name, including
  `tempfile`'s `mkstemp`, `NamedTemporaryFile`, `TemporaryFile` and
  `TemporaryDirectory`, or that left a file under a new random name each run;
- a run in which an observed Python process **forked** (`os.fork`, `forkpty`,
  `multiprocessing` with the `fork` or `forkserver` start method, `subprocess`
  with `preexec_fn`): what a forked child writes is not observed. This is a
  **current limitation**: forked children are not observed yet, and no later
  release is committed to observing them. It matters on Linux, where
  `multiprocessing` forks by default before Python 3.14, so a workload that uses
  worker processes through that default reads `not_compared`;
- a run in which a process **started a program that is not shown to report its file
  writes**: a shell (`sh -c`, `os.system`, `shell=True`), a compiled program,
  `python -I`, `-E` or `-S` (also in an `env -S` shebang), a Python started with a
  `PYTHONPATH` that does not reach the observers, or a Python whose observers failed
  to start. Only a
  Python interpreter, or a script that names one, started with the observers'
  environment counts as observed. A launcher that is a compiled program, such
  as `mpirun`, `mpiexec` or `srun`, is not Python: a workload run through one
  (as the replayed command, or started from a replayed Python process) reads
  `not_compared`, and so does one run through any other launcher the replay
  cannot show to be observed. This is a **current limitation**; what a rank or
  task writes is not compared. One started program is not counted as such, the
  **system `uname`** that Python's `platform.platform()` runs (`uname -p`; the `openai`
  client runs it once per process, when it builds request headers). It qualifies
  only when all of this holds: it is started with `subprocess.Popen`, never
  `os.posix_spawn` or a shell; the file `exec` would run is a native executable in
  `/usr/bin`, `/bin`, `/usr/sbin` or `/sbin` (a program of the same name earlier on
  `PATH`, a relative `PATH` entry or a name with a directory does not qualify); it is
  called `uname`, with only the flags `-a -m -n -o -p -r -s -v -i` and no operand;
  it runs no `preexec_fn`; and the child's environment has no `LD_*`, `DYLD_*`,
  `MALLOC*`, `Malloc*`, `GLIBC_*` or `GCONV_*` variable (so on a system that sets
  `LD_LIBRARY_PATH`, as many module environments do, it does not qualify). Without
  an `env`, the child's environment is read as the C library holds it, so a variable
  put there with `os.putenv` counts; on a platform where that cannot be read (only
  Linux is tested), the probe does not qualify. The read takes no lock, so a native
  thread that calls `setenv` at that moment could race it: an environment that
  cannot be read is not a probe, but a crash in that narrow window cannot be
  caught. Any other program, flag or
  environment still counts. A probe is not recorded in the capsule's file-effects
  record. During a replay, the same probe is counted in
  `replay_contract.child_processes_read_only_probes` and listed in
  `child_processes_argv0`, not in `child_processes_spawned` or
  `child_processes_unobserved`. A call of `subprocess` with an absolute program path
  and `close_fds=False` starts the program through `os.posix_spawn`, so it does not
  qualify either (a bare name `uname` does). `ctypes.util.find_library` (it runs
  `ldconfig -p`, as numba- or torch-style workloads do) and `platform.architecture()`
  (it runs `file -b`) do not qualify: a capture that runs them reads `not_compared`,
  and a replay that runs them reads `diverged`;
- a capsule recorded by an earlier release, which observed opens only;
- a recorded file that is absent with neither a removal nor a rename observed.

A dashboard result that was stored as `faithful` without every required
comparison is shown as `not_compared`, with the missing checks named.

So a faithful replay of a run that failed is `status: failure` with
`fidelity.verdict: faithful` (and exits with the replayed code, or `0` under
`--require-faithful`); a replay that exited 0 but printed something else is
`status: success` with `verdict: diverged`.

What "recorded" means for the output streams: only `nova capture`
(`capture_mode: cli-wrapper`) records them, and it writes a stream only when it
is not empty. A capsule that carries ADR-0251 `evidence_digests` binds every
file it holds, so an absent stream there was empty; in an older capsule an
absent file cannot be told apart from an unrecorded one, and the check is
`null` (`not_compared`). A stream that no longer matches its evidence digest,
one operator maskers (ADR-0135) changed at capture or in the replay capsule, or one the secret scanner redacted
under a different rule pack than the replay's is not compared either. In a capsule
whose `metadata.workload_output` is `incomplete`, a stream that
`metadata.incomplete_streams` names is not compared, nor is either stream when none
is named (experimental): part of what the run printed is not in it. The
replayed streams go through the same built-in secret scanner before they are
stored, so a secret the scanner redacted at capture compares equal.

**Declared volatile-token rule set** (`normalization: volatile-ids/1`, works
today, `replay/_normalize.py`). A workload prints ids it generates itself —
LangChain prints `lc_<uuid4>` message content-block ids — so a replay whose
every model and tool call was served printed different stdout bytes (a real
LangChain + MCP workload: identical after masking UUIDs, `diverged` before). The
required stdout check therefore compares the stream after one rule: every RFC
4122 UUID in canonical 8-4-4-4-12 form (version 1–5, variant `10xx`) becomes
`<uuid:N>`, N its order of first appearance — so an id printed twice in the
recording must be printed twice in the replay. Nothing else is masked:
timestamps, pids, temporary paths, `uuid.hex` (no hyphens), RFC 9562 versions
6–8, and stderr are compared as they are. The raw byte comparison stays in the
result as the advisory `stdout_sha256`, so a difference the rule hides is still
visible. A new rule is a new version; the result names the version that produced
its verdict. A log line written by code that never runs under mocked replay —
the httpx transport's `HTTP Request:` line, an in-process MCP server's request
log — still differs, on stderr, which is advisory
(`tests/replay/test_tool_choice_round_trip_e2e.py`).

#### File effects

(Works today for the local runner, `capture/file_effects.py`; experimental.)
`nova capture` records what the workload's Python process(es) did to files,
using CPython audit events in every Python process that loads the capture
loader:

- **writes**: the `open` event (`open`, `io.open`, `FileIO`, `os.open` with a
  write mode or `O_WRONLY`/`O_RDWR`/`O_CREAT`/`O_APPEND`/`O_TRUNC`),
  `os.truncate`, `os.link` and `os.symlink`;
- **renames**: `os.rename` (`os.rename`, `os.replace`, `shutil.move`,
  `Path.replace`);
- **removals**: `os.remove` (`os.remove`, `os.unlink`, `Path.unlink`). A
  `shutil.rmtree` is seen only through the files it unlinks; the directories
  it removes raise `os.rmdir`, which is not observed, so directory removal
  (like directory creation) is not recorded;
- **SQLite**: `sqlite3.connect` of a database file that can be written. SQLite
  writes rows from C code, so the connection is what is observed and the
  database file is compared by content. A database with a pending write-ahead
  log or journal is not comparable, and a database never counts as outcome
  evidence.

After the workload ended, `file-effects.json` holds each path with its state
(`sha256`, or `absent`, `not_regular`, `too_large` above 1 GiB, `unreadable`):
paths and digests, never contents. A path is stored relative to the working
directory, `~/…` under the home directory, or absolute; replay resolves it the
same way against its own directories. The replay dispatcher installs the same
hook in the replayed process(es). The result distinguishes:

| `finding` | Meaning | `equal` |
|---|---|---|
| `matched` | every recorded effect was compared and matches: the replay wrote, renamed or removed each file and its end state is the recorded one | `true` |
| `no_file_effects` | the record is complete and lists none: a verified absence | `true` |
| `differs` | a recorded effect was compared and differs, or the replay left a moved file at its old name | `false` |
| `not_observed` | the observation is missing or incomplete: no usable record, the replay's effects unknown, a recorded effect the replay did not repeat, a file it did not change, a file written and then deleted, one too large or unreadable, or one absent for no observed reason | `null` |

**A confined replay reads only its working directory** (experimental). These
checks run outside the sandbox, over paths the capsule records and paths the
replayed processes report. Under `--hermetic` and in a server replay, only a
regular file inside the replay's working directory, reached through no symbolic
link, is read or looked up. A recorded effect on any other path, or behind a
link, is not compared (`not_observed`), and a path only the replay wrote is listed
with `replayed: not compared`. A replay without `--hermetic` reads the paths as
recorded, wherever they are.

**Nothing is excluded for its name, or because it was deleted.** A file the run
wrote and then deleted may have held an output, so it is `not_compared`. Opens
made by NovaFabric's own code are not the workload's and are not recorded.
Every other exclusion is one of four rules, and each excluded path is listed in
`excluded` with its rule:

| Rule | What it covers | Why it cannot be a workload output |
|---|---|---|
| `moved_to_compared_file` | a written path renamed to a file that is there at the end (an atomic write), with no removal on the way and nothing written or moved into the old name afterwards, in any process (ordered by the monotonic clock) | the old name is empty because the file itself moved; it is compared where it went |
| `stdlib_tempdir_probe` | the open and unlink CPython's `tempfile` makes to find a usable temporary directory | that function takes nothing from the workload, writes the constant `blat` to a random name and unlinks it before returning |
| `import_bytecode_cache` | the cache file the import system writes while it loads a module (`get_code`) | the interpreter derives both its name and its content from a source file. A `py_compile` or `compileall` output, a `.pyc` the workload writes, and a direct call of the loader's private cache writer are not covered |
| `kernel_or_device_interface` | a name that leads, in the process that used it, into `/proc`, `/sys`, or `/dev` other than `/dev/shm` | interfaces to the kernel and devices, not files that persist. `/proc/self/cwd/report.csv` leads to `report.csv`, which is compared |

A removal or rename of a file the workload did not write is an effect too: the
replay has to repeat it.

**What is not observed.** These leave no trace in the record, so the verdict
can be `faithful` whether or not they happened, and `faithful` says nothing
about them: writes by C code that raises no audit event (SQLite through
`ATTACH`, HDF5, DuckDB, `ctypes`), writes by a program started by C code, or by
a child forked from C code without Python's fork hooks, directory creation and
removal, and changes of mode, owner or timestamps. A replay that opens a
leftover, writes nothing and then sets its modification time is counted as
having written it. A file written by a library with a compiled core is in the
same position unless that library goes through a Python call that raises an
audit event; the replay does not check any particular library, so `faithful`
makes no statement about files written natively by other extension modules. A rename the system refuses (for a permission, say) is still
read as a rename. An
`os.open(…, dir_fd=…)` from workload code is resolved against the working
directory. Intermediate contents are not compared: only the state at the end.
A file written at a path the recording never had is reported in the advisory
`file_writes_not_recorded` and not judged, because such names are often
volatile. A digest of a small file that holds a guessable secret can be
brute-forced. The intervention mode has no fidelity block: a counterfactual is
expected to differ; compare its capsule with `nova diff`.

**Known to read `not_compared` although the run was repeated** (the contract
prefers this to guessing): a `sqlite3` query that only reads, on a database not
opened with `mode=ro`; a `logging.FileHandler`, or any file opened for append,
that wrote nothing; any fork, whether or not the child wrote a file; and any
started shell or non-Python program, whether or not it wrote a file. Linux
`multiprocessing` workers and programs started through an `mpirun` or `srun`
launcher are therefore likely to read `not_compared`. These are **current
limitations**, not planned work: the replay does not observe forked children or
programs it cannot show to report in, and no target release is set. Files that a
compiled library writes inside an observed Python process are the opposite case:
nothing records them, so they do not make the verdict `not_compared`, and
`faithful` does not cover them (see above).

**The replay capsule.** A mocked replay that ran writes a minimal Run Capsule
into its replay directory, beside `replay_result.yaml` (when NovaSeal is configured it is
sealed after `replay_result.yaml` is written, so the seal covers that file and nothing is
written into the capsule afterwards)
(`replay/_replay_capsule.py`): `capsule.yaml` hard-marked `replay_mode: mocked`
with `replay_of_run_id`, the replayed exit code and status; `model-calls.jsonl`
and `tool-calls.jsonl` holding the recorded records the replay served (and those
a served nested boundary covered) in the order it reached them, plus a
placeholder record (`extensions["io.novafabric.replay_placeholder"]`: `live`,
`refused` or `unmatched`) for each call that was not served — one record per
call: a call that diverged and then ran live, or was refused, under
`--permissive` is one `live` or `refused` record — the replayed
process's own requests are not recorded, so a placeholder carries no request or
response. A placeholder holds only what the replay observed: a fresh ULID,
`schema_version`, the tool name (or model provider), the mutation class when
known, the surface (`io.novafabric.replay_surface`), and `status: denied` when
the replay stopped the call before it ran (no `status` when it ran live: the
replay did not see how it ended). It has no timing, span, arguments or result,
and validates against the shipped `tool-call` / `model-call` schemas, which
require the other fields only on records without the placeholder mark (works
today, new in v0.109.0; before, placeholders failed schema validation). `nova diff`
marks a pair holding one with `replay_placeholder_a` / `replay_placeholder_b`
and prints `(replay placeholder: live, not recorded)`; the pair still counts as
changed, so `--assert-no-regressions` fails on it; `outputs/stdout.txt` / `outputs/stderr.txt`, written only when not
empty; an `env.lock` of the replaying host; and `redaction-proof.json`. The
streams are copies of the capsule's records as it stores them (redacted), so
the replay directory holds the same prompts, responses and — at the `forensic`
capture level — tool arguments and results as the capsule, as an intervention
capsule does; the replay adds no value of its own, and deleting or
crypto-shredding the capsule does not reach these copies. So

```bash
nova diff --assert-no-regressions <capsule> <replays-dir>/<replay_id>
```

exits 0 for a faithful replay and 1 when the outputs or calls changed
(`tests/replay/test_replay_fidelity_e2e.py`). The environment section compares
the replaying host with the recording one, so a replay on another interpreter or
OS is a change there and not in the verdict.

## Support matrix

Generated from `replay/_support_matrix.py` by
`scripts/gen_replay_support_matrix.py`; `tests/replay/test_support_matrix_is_generated.py`
fails if this table drifts from the rows, if a row's "served"/"refused" claim
drifts from the methods the dispatcher actually patches, or if a cited test no
longer exists. Edit the rows, not this table.

"Refused" means strict mocked replay raises `ReplayUnsupportedSurfaceError`
instead of letting the call reach the network; with `--permissive` it runs live
and is counted in `replay_contract.model_calls_live`.

**Under `--hermetic`**, what `--permissive` lets through depends on the backend. Landlock +
seccomp lets no send out (no TCP even to loopback, no UDP, no Unix sockets), so such a model
call is printed as blocked, counted in `replay_contract.model_calls_blocked` and not in
`model_calls_live`, and written to the replay capsule as a `refused` placeholder. The run is
still never `faithful`. bubblewrap keeps its calls counted live: it cuts the host network,
but a server inside the sandbox, or a Unix socket on a visible path, can answer them.

**No vendor API has been live-validated.** "Served" and "works today" describe tests run
offline, against stand-ins, loopback providers and local servers. In particular, the
OpenAI-compatible and Gemini REST conformance tests
(`tests/replay/test_provider_conformance.py`) use synthetic payloads written to the public
API shapes: nothing was recorded from, or checked against, Mistral, DeepSeek, Qwen or
Google. Check capture and replay against your own provider before relying on them.
The case-by-case result of those tests, with the SDK versions, is in
`tests/fixtures/provider-conformance/contract.json`. Their tool function writes its own log,
separate from the replay report: a `record.tool` function captured at forensic is served
without running (the verdict is then `not_compared`, because the file its body writes is not
written again); captured at the default level it is refused; an undeclared one runs live and is
named, and `--refuse-undeclared` stops it on the OpenAI SDK but not on Gemini REST. These are
results against the stubs above, not against a vendor.

<!-- BEGIN GENERATED: replay-support-matrix (scripts/gen_replay_support_matrix.py) -->

| Provider / API surface | Capture | Mocked replay | Streaming | Async | Status | Evidence |
|---|---|---|---|---|---|---|
| OpenAI Chat Completions `create` | SDK hook: full response incl. `tool_calls`; a streamed response is folded into one record (`nova.streaming`) | **Served** | served: the record is replayed as chunks (usage chunk when requested); a stream that never delivered a finish reason is recorded with `finish_reason: null` and served without a finish-reason or usage chunk | served | works today | `test_tool_choice_round_trip_e2e.py::test_openai_tool_calls_round_trip_through_capture_and_mocked_replay`; `test_model_surface_coverage_e2e.py::test_s14_async_chat_completions_round_trip`; `test_model_surface_coverage_e2e.py::test_s15_streamed_chat_completions_round_trip`; `test_model_surface_coverage_e2e.py::test_s15_async_streamed_chat_round_trip`; `test_undelivered_stream_endings.py::test_a_chat_stream_that_never_finished_is_recorded_and_replayed_without_one`; `test_provider_conformance.py::test_openai_compatible_replay_serves_every_call_without_reaching_the_provider`; `test_provider_conformance.py::test_openai_compatible_async_and_failed_calls_are_recorded_and_served` |
| OpenAI `chat.completions.stream()` helper | through `create(stream=True)` | **Served** — the SDK's own stream accumulator runs on the replayed chunks | served | same path, not tested | works today | `test_model_surface_coverage_e2e.py::test_s15_chat_stream_helper_round_trip` |
| OpenAI Responses API `create` | SDK hook: output text and `function_call` items (as `tool_calls`), marked `io.novafabric.api_surface: openai.responses`; streamed calls recorded from the terminal event | **Served** — rebuilt `Response`; reasoning and hosted-tool output items are not recorded, so not served | served: the record is replayed as the event sequence, incl. `responses.stream()`, in the recorded event order (experimental) | served | works today | `test_model_surface_coverage_e2e.py::test_s16_responses_api_round_trip_with_function_call`; `test_model_surface_coverage_e2e.py::test_s16_streamed_responses_api_round_trip`; `test_mocked_replay_contract.py::test_s11_a_chat_recording_is_not_served_to_the_responses_api` |
| OpenAI `chat.completions.parse`, `responses.parse` | wire hook: request only | Refused | — | refused | unsupported | `test_mocked_replay_contract.py::test_s17_unsupported_model_surfaces_are_refused` |
| OpenAI legacy `completions.create` | wire hook: request only | Refused | refused | refused | unsupported | `test_mocked_replay_contract.py::test_s17_unsupported_model_surfaces_are_refused`; `test_provider_conformance.py::test_openai_compatible_an_unsupported_method_is_refused_not_sent` |
| `with_raw_response` / `with_streaming_response` (any served surface), including non-streaming `langchain-openai` and `langchain-anthropic` calls (checked 1.8.8 and 1.9.0) | recorded on its own surface; when not streamed and already read, OpenAI calls record the model, token counts and finish reason, plus the reply at capture level `forensic` only, and Anthropic `messages.create` records the reply (experimental); otherwise without a response | Refused — the caller expects an HTTP response wrapper, which replay cannot build | refused | refused | unsupported | `test_mocked_replay_contract.py::test_s17_unsupported_model_surfaces_are_refused`; `test_sdk_stream_capture.py::test_raw_response_calls_are_recorded_without_choices`; `test_openai_raw_response.py::test_a_raw_response_record_is_never_served`; `test_anthropic_raw_response.py::test_a_raw_response_record_is_never_served` |
| Anthropic Messages `create` (non-streamed, and async) | SDK hook: full response incl. `tool_use`; finish reason mapped to the schema enum, raw value kept; a streamed response is folded into one record | **Served** — raw `stop_reason` served back | served: the record is replayed as raw stream events; no `message_delta` / `message_stop` when the stream delivered no `stop_reason` (`finish_reason: null`) | served | experimental (tested against a stand-in `anthropic` package; no test runs the real SDK's non-streamed or async `create`) | `test_tool_choice_round_trip_e2e.py::test_anthropic_tool_use_round_trips_through_capture_and_mocked_replay`; `test_model_surface_coverage_e2e.py::test_s14_async_anthropic_messages_round_trip`; `test_model_surface_coverage_e2e.py::test_s15_streamed_anthropic_messages_round_trip`; `test_undelivered_stream_endings.py::test_an_anthropic_stream_without_a_stop_reason_is_recorded_and_replayed_without_one` |
| Anthropic Messages streamed `create(stream=True)` (sync, real SDK) | SDK hook: the stream is folded into one record when it ends | **Served** — raw stream events; a plain text stream is compared byte for byte, a citation, a block the capsule does not hold (by default every `thinking` and `redacted_thinking` block), a withheld block or a block that arrived in more pieces than replay serves is reported as not compared | served | not tested against the real SDK (stand-in only; see the row above) | works today (real SDK in CI: sync text stream) | `test_stream_blocks_anthropic_sdk.py::test_the_verdict_says_whether_each_block_was_served_as_it_arrived` |
| Anthropic replies with blocks other than `text` / `tool_use` (for example `thinking`) | by default only the type and count of such a block are kept, in `extensions["io.novafabric.content_blocks_not_recorded"]`; with `NOVA_CAPTURE_LEVEL=forensic` the block is stored as delivered, under `extensions["io.novafabric.content_blocks"]`, redacted and withheld like other response text (experimental) | **Served** — by default without those blocks, with a warning that the reply is incomplete. A stored block is served only while it is what was delivered: one that redaction or masking rewrote, or that a redaction rule matches, is left out with a warning that says why. The `signature` of a `thinking` block is not read by the rules for keys without a prefix, which its random text matches by chance; `redacted_thinking` data often matches one, and such a block is left out. A block between two text blocks is served after the joined text; text citations are not kept | served | served | experimental (tested against a stand-in `anthropic` package) | `test_content_blocks_not_recorded.py::test_blocks_that_are_not_kept_are_counted_by_type_without_their_content`; `test_reply_blocks.py::test_every_block_is_served_back_in_its_place`; `test_reply_blocks.py::test_a_streamed_reply_is_served_back_with_its_blocks`; `test_reply_blocks.py::test_a_secret_in_a_thinking_block_is_redacted_and_the_block_withheld` |
| Anthropic `messages.stream()` helper | SDK hook: the final message (text, `tool_use`, usage, stop reason), folded from the events the workload consumed (`io.novafabric.sdk_helper`) | **Served** — as the SDK's own stream manager over the recorded events; a capsule with no recorded helper call (captured before this) is refused | served | served | experimental | `test_anthropic_stream_helper.py::test_a_consumed_stream_records_the_final_message`; `test_anthropic_stream_helper.py::test_mocked_replay_serves_a_recorded_stream_helper_call`; `test_anthropic_stream_helper.py::test_mocked_replay_serves_the_async_helper`; `test_anthropic_stream_helper.py::test_a_capsule_without_recorded_stream_calls_still_refuses_the_helper` |
| Anthropic `beta.messages` | wire hook: the request and the response bytes, with model, usage and finish reason (as generic wire below, experimental) | Refused — preflight reports the call as not servable and names the method (`io.novafabric.unserved_sdk_surface`) | refused | refused | unsupported | code: `UNSUPPORTED_MODEL_SURFACES` (checked against stand-in modules only) |
| Recorded model errors on any served surface (rate limit, 4xx, 5xx after the SDK's retries, timeout, connection error) | SDK hook: one logical error record with the exception class, status, parsed body, request id and retry/rate-limit headers (`io.novafabric.sdk_error`); each HTTP attempt is a transport record | **Served** — the same SDK exception class is raised at the recorded position (allow-listed classes only); transport attempts are never served; an error that cannot be rebuilt faithfully is refused | served: raised at `create` when the SDK raised there; when the stream failed part-way (an in-stream error event, a dropped connection), the delivered content is served without closing or terminal events, then the exception is raised | served | works today for OpenAI (real SDK, golden scenario S22); experimental for Anthropic (stand-in package only); capsules captured before the error detail was recorded are refused | `test_recorded_model_errors_replay.py::test_rate_limit_is_replayed_as_rate_limit_error_with_status_429`; `test_recorded_model_errors_replay.py::test_a_call_retried_twice_then_successful_is_served_as_the_success`; `test_recorded_model_errors_replay.py::test_recorded_errors_replay_on_every_openai_surface`; `test_recorded_model_errors_replay.py::test_recorded_anthropic_errors_are_replayed`; `test_recorded_model_errors_replay.py::test_an_unknown_error_class_fails_closed`; `test_recorded_model_errors_replay.py::test_legacy_capsule_replays_until_its_unrebuildable_error_then_fails_closed`; `test_recorded_model_errors_replay.py::test_an_error_event_mid_stream_is_replayed_after_the_delivered_chunks`; `test_recorded_model_errors_replay.py::test_a_connection_dropped_mid_stream_is_replayed_after_the_delivered_chunks`; `test_recorded_model_errors_replay.py::test_a_responses_stream_dropped_mid_way_is_replayed`; `test_recorded_model_errors_replay.py::test_an_anthropic_error_mid_stream_is_replayed`; `test_recorded_model_errors_replay.py::test_a_mid_stream_error_that_cannot_be_rebuilt_is_refused_before_any_chunk`; `test_fidelity_errors_and_wire.py::test_capture_and_replay_write_the_registered_output` |
| OpenAI Responses API response with `status: failed` or `incomplete`, or a stream that delivered an `error` event | SDK hook: the Response's own `status`, `incomplete_details` and `error`, verbatim (`io.novafabric.response_status`); `failed` is also `status: error` on the record; a yielded `error` event is kept verbatim (`io.novafabric.stream_error_event`, `status: error`) | **Served** — returned, never raised -- the SDK returns these responses and yields the `error` event; the recorded status, reason and error are served as recorded | served: ends with the recorded terminal event (`response.failed`, `response.incomplete`); after an `error` event, the delivered events, then that event, and no terminal event | served | works today; a failed response captured before its status was recorded is refused (re-capture) | `test_recorded_model_errors_replay.py::test_a_failed_responses_response_is_returned_not_raised`; `test_recorded_model_errors_replay.py::test_an_incomplete_responses_response_keeps_its_recorded_reason`; `test_recorded_model_errors_replay.py::test_a_failed_response_captured_before_its_status_was_recorded_is_refused`; `test_undelivered_stream_endings.py::test_a_responses_error_event_is_recorded_and_replayed_as_delivered`; `test_fidelity_errors_and_wire.py::test_capture_and_replay_write_the_registered_output` |
| Non-Python clients via `nova api-proxy` | request and reply, streamed (merged) or not: text, canonical `tool_calls`, finish reason, token usage with cache counts | Not intercepted — replay patches Python SDKs | — | — | capture only | `tests/test_api_proxy.py` |
| Hugging Face `InferenceClient` / `AsyncInferenceClient` (router, Endpoints) | wire hook, the router and Endpoints hosts (any provider route): request, requested model and selector, status, timing; since ADR-0324 the response too, as generic wire bytes copied as the workload reads them (never read ahead); the reported model is read from an OpenAI-shaped reply that names one, the served provider is not parsed (no response field names it); token counts are read from an OpenAI-shaped response | **Served** — by the generic wire engine (ADR-0324) at the httpx/httpx2 transport, like any registry model host; tested end to end through the real `InferenceClient` (sync, async, streamed; the tests skip when `huggingface_hub` is not installed); a client's lookup of the model on the Hub (`GET huggingface.co/api/models/<id>`, made with an explicit provider) has no recorded answer: a strict replay refuses it (`hub_lookup_unserved`) and `--permissive` lets it run; a 2.x client's background `GET huggingface.co/api/agent-harnesses` is answered with a local 404 and listed as informational `side_requests_unserved`, never sent; a capsule recorded before ADR-0324 holds no response, so a strict replay refuses it (`ModelSurfaceNotServable`, ADR-0319) | served as the recorded chunks | served (httpx transport) | experimental | `test_hf_inference_capture.py::test_a_hugging_face_record_is_a_generic_wire_call_with_its_response`; `test_hf_inference_capture.py::test_only_the_two_hugging_face_inference_hosts_are_classified`; `test_hf_inference_capture.py::test_a_streamed_response_is_not_read_by_the_hook`; `test_hf_inference_capture.py::test_real_inference_client_sync_chat_is_recorded_once_with_honest_identity`; `test_hf_inference_capture.py::test_the_reported_model_is_what_the_reply_named_not_what_was_requested`; `test_hf_inference_replay_e2e.py::test_a_real_inference_client_call_round_trips_through_mocked_replay`; `test_hf_inference_replay_e2e.py::test_a_model_lookup_on_the_hub_is_refused_not_sent_during_strict_replay`; `test_generic_wire_replay_e2e.py::test_a_mistral_chat_completion_round_trips` |
| Google Gemini API and Vertex AI over HTTP (`google-genai` REST: `generativelanguage.googleapis.com`, `[<region>-]aiplatform.googleapis.com`) | wire hook (`gcp.gemini`, `gcp.vertex_ai`): recorded with its response by the generic wire layer (row below); `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`: request, status, timing only | **Served** — served by the generic wire layer at the `httpx` transport (row below); with responses off a strict replay **refuses to start** (`ModelSurfaceNotServable`, ADR-0319) and `--permissive` runs it **live**, reported in `model_calls_not_servable`; a client using its own `httpx` transport (`MockTransport`, a delegating `BaseTransport`) is served the same way (ADR-0324 amendment); a gRPC transport is not recorded, and `grpcio` connects in native code the network observer does not see, so no replay check fails on it (a process that opens a `grpcio` channel is named in `network_observation_gaps`, the coverage is `partial` and the verdict is never `faithful`) | as the generic wire row | as the generic wire row | experimental | `test_gemini_vertex_not_servable_e2e.py::test_by_default_the_response_is_recorded_and_the_record_is_servable`; `test_gemini_vertex_not_servable_e2e.py::test_without_wire_responses_strict_replay_refuses_it_up_front`; `test_gemini_vertex_not_servable_e2e.py::test_without_wire_responses_permissive_runs_it_and_counts_it_not_servable`; `test_gemini_vertex_not_servable_e2e.py::test_a_call_through_a_custom_transport_is_served_from_the_capsule`; `test_generic_wire_replay_e2e.py::test_gemini_generate_content_and_an_openai_compatible_local_server_are_served`; `test_gemini_vertex_not_servable_e2e.py::test_look_alikes_and_other_google_apis_are_not_gemini_or_vertex`; `test_provider_conformance.py::test_gemini_replay_serves_every_call_without_reaching_the_provider`; `test_provider_conformance.py::test_gemini_async_stream_and_tool_calls_are_served_at_forensic` |
| Hugging Face `smolagents` tool calls (`novafabric.adapters.smolagents`) | observed per agent step: tool name, argument digest, step outcome; the framework reports no per-call result, and a `CodeAgent` step is one `python_interpreter` call | Not intercepted — runs **live**; the record carries a surface marker replay does not intercept | run stream preserved; capsule closes when it ends or is abandoned | — | capture only | `test_smolagents.py::test_tool_records_are_observe_only_and_never_a_replay_surface`; `test_smolagents.py::test_a_real_code_agent_records_one_python_interpreter_call_and_never_the_code` |
| Ollama `/api/chat`, `/api/generate` over `httpx`/`httpx2` (raw HTTP, the `ollama` SDK, `langchain_ollama`; ADR-0320) | wire hook: the response too -- text, `tool_calls`, `done_reason`, `prompt_eval_count`/`eval_count`, marked `io.novafabric.api_surface: ollama.chat` / `ollama.generate`; a streamed (NDJSON) body is copied as the workload reads it and recorded when the read ends | **Served** — at the httpx transport -- also for a client with its own transport (`MockTransport`, a delegating `BaseTransport`; ADR-0324 amendment) -- for registry-matched Ollama hosts (incl. `OLLAMA_BASE_URL`/`OLLAMA_HOST` at call time) and hosts the capsule recorded; one queue per endpoint, in order; exhaustion and endpoint mismatch fail closed; records captured before ADR-0320 (no response) are never served; every other Ollama endpoint (`/api/embed`, `/v1/...`, `/api/tags`) is a generic wire call (ADR-0324) in a capsule recorded since; in an older capsule `/api/embed` is refused like any unserved model call and `/api/tags`, `/api/show`, `/api/version`, `/api/ps` run no model, so they run live and their connections are reported (ADR-0319) | served as NDJSON in the recorded chunks, ending with the `done` object; without it when the capture never received one; `stream_bytes` says whether byte for byte | served | experimental | `test_ollama_replay_e2e.py::test_ollama_chat_and_generate_round_trip_streamed_and_not`; `test_ollama_replay_e2e.py::test_a_tool_calling_ollama_response_round_trips`; `test_ollama_replay_e2e.py::test_an_abandoned_stream_is_recorded_as_such_and_replayed_as_delivered`; `test_ollama_replay_e2e.py::test_ollama_queue_exhaustion_fails_closed`; `test_ollama_replay_e2e.py::test_a_surface_mismatch_fails_closed`; `test_ollama_replay_e2e.py::test_a_record_without_a_response_is_never_served_empty`; `test_ollama_replay_e2e.py::test_the_ollama_sdk_round_trips`; `test_ollama_replay_e2e.py::test_langchain_ollama_round_trips`; `test_client_transport_serving.py::test_an_ollama_call_through_a_mock_transport_is_served` |
| AWS Bedrock `Converse` / `ConverseStream` through `boto3`/botocore (`bedrock-runtime` client, `langchain_aws.ChatBedrockConverse`) | urllib3 wire hook: the response too -- text and `toolUse` blocks (canonical `tool_calls`), `stopReason`, `usage`, the block layout and the rest of the body; `modelId` from the URL, `inferenceConfig`, `system`/`toolConfig`; marked `io.novafabric.api_surface: aws.bedrock.converse` / `.converse_stream`; the body is copied as botocore reads it and recorded when the read ends; SigV4 headers are never recorded | **Served** — at urllib3 `HTTPConnectionPool.urlopen`, for `bedrock-runtime.*` hosts, `AWS_ENDPOINT_URL_BEDROCK_RUNTIME`/`AWS_ENDPOINT_URL_BEDROCK` at call time and hosts the capsule recorded; botocore parses the served bytes; one queue per API, in order, signatures ignored; a recorded HTTP error (e.g. a throttle botocore retried) is served back as recorded; exhaustion and Converse/ConverseStream mismatch fail closed; `InvokeModel` is recorded without a response and refused; control-plane (`bedrock`) calls run no model: not refused, they run live | `ConverseStream`: the recorded events re-encoded as an AWS event stream; an abandoned stream is flagged `stream_complete: false` and served as delivered; `stream_bytes` says whether byte for byte, apart from AWS's random padding | — (boto3 is sync; aiobotocore over aiohttp is not served) | experimental | `test_bedrock_replay_e2e.py::test_converse_and_converse_stream_round_trip`; `test_bedrock_replay_e2e.py::test_a_tool_use_turn_and_its_tool_result_round_trip`; `test_bedrock_replay_e2e.py::test_a_different_tool_result_is_reported_by_the_echo_check`; `test_bedrock_replay_e2e.py::test_an_abandoned_stream_is_recorded_as_such_and_replayed_as_delivered`; `test_bedrock_replay_e2e.py::test_a_recorded_http_error_and_a_throttled_retry_are_served_as_recorded`; `test_bedrock_replay_e2e.py::test_bedrock_queue_exhaustion_fails_closed`; `test_bedrock_replay_e2e.py::test_converse_stream_where_converse_was_recorded_fails_closed`; `test_bedrock_replay_e2e.py::test_invoke_model_is_recorded_without_a_response_and_refused`; `test_bedrock_replay_e2e.py::test_a_control_plane_call_runs_no_model_and_is_not_refused`; `test_bedrock_replay_e2e.py::test_langchain_chat_bedrock_converse_with_tools_round_trips`; `test_bedrock_wire_capture.py::test_an_unread_body_is_not_read_ahead_and_is_recorded_when_read`; `test_bedrock_serving.py::test_a_converse_stream_record_is_served_back_event_for_event` |
| Any registry model host over `httpx`/`httpx2`, `requests` or `aiohttp` that no dedicated server claims: Mistral, Cohere, Together, Gemini REST, OpenAI-compatible local servers, raw HTTP (generic wire, ADR-0324) | wire hook: the request, a match key (method, path, digest of the canonical query and body, credentials excluded) and the response: status, allowlisted headers (never `set-cookie`/`location`), the body as UTF-8 text chunks in read order, copied as the workload reads it; marked `io.novafabric.api_surface: generic-wire`; not under an SDK call (the SDK hook records those); `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records no body | **Served** — at the httpx/httpx2 transport, urllib3 `HTTPConnectionPool.urlopen` (how `requests` sends) and aiohttp `ClientSession._request` (an `aiohttp` response is stored only when captured with `NOVA_CAPTURE_LEVEL=forensic`; trace configs and client middlewares do not run for a served call), only when the capsule holds such a record; an httpx client with its own transport (`MockTransport`, a delegating `BaseTransport`, an `HTTPTransport` subclass overriding `handle_request`) is served before that transport runs, each request served or counted once on its own thread; one ordered queue; a request that differs in method, `gen_ai.system`, path or canonical query/body is the `wire_request_mismatch` divergence (strict: refused, never live; `--permissive`: runs live, counted); headers are ignored; a recorded HTTP error (e.g. a 429 the client retried) is served back as recorded | served as the recorded chunks (SSE, NDJSON or any text framing); `gzip`/`deflate` streams are served decompressed; a `br`/`zstd` stream over `httpx` or a binary body is not recorded (refused); over `aiohttp` a redirected response, a body read with `auto_decompress=False` and compressed, or a request body that is `FormData`, a file or an iterator is not recorded either | served (httpx `AsyncClient`; `aiohttp` `ClientSession` when captured with `NOVA_CAPTURE_LEVEL=forensic`) | experimental | `test_generic_wire_replay_e2e.py::test_a_mistral_chat_completion_round_trips`; `test_generic_wire_replay_e2e.py::test_a_streamed_sse_response_is_replayed_with_identical_chunks`; `test_generic_wire_replay_e2e.py::test_gemini_generate_content_and_an_openai_compatible_local_server_are_served`; `test_generic_wire_replay_e2e.py::test_a_changed_request_body_at_replay_is_a_divergence_never_live`; `test_generic_wire_replay_e2e.py::test_a_changed_request_body_under_permissive_runs_live_and_is_counted`; `test_generic_wire_replay_e2e.py::test_changed_volatile_headers_and_credentials_still_match`; `test_generic_wire_replay_e2e.py::test_a_recorded_http_error_and_its_retry_are_served_as_recorded`; `test_wire_serving.py::test_a_served_record_never_carries_a_header_outside_the_allowlist`; `test_wire_serving.py::test_capture_stores_a_body_only_for_a_logical_call_no_dedicated_server_claims`; `test_wire_custom_transport_e2e.py::test_a_call_through_a_custom_transport_is_served_from_the_capsule`; `test_wire_custom_transport_e2e.py::test_a_changed_request_through_a_custom_transport_is_refused_before_it_runs`; `test_wire_custom_transport_e2e.py::test_permissive_counts_a_live_call_through_a_custom_transport_once_and_names_it`; `test_client_transport_serving.py::test_a_refused_sdk_call_run_live_is_counted_once_and_never_served_on_the_wire`; `test_fidelity_errors_and_wire.py::test_capture_and_replay_write_the_registered_output`; `test_aiohttp_wire.py::test_a_call_is_recorded_with_its_response_and_served_without_the_provider`; `test_aiohttp_wire.py::test_a_stream_is_served_as_delivered`; `test_aiohttp_wire.py::test_a_request_the_capsule_does_not_hold_is_refused` |
| Registry model calls over `urllib3` directly (e.g. Bedrock `InvokeModel`) or over `aiohttp` captured below `forensic`, over `urllib.request`, other providers' gRPC SDKs, a generic-wire body not recorded (recording off, a `br`/`zstd` stream over `httpx`, binary, over the cap, the request raised), or a served surface whose response was not recorded | wire hook: request only (and why the response was not recorded) | Refused — not served, so a strict replay **refuses to start** (`ModelSurfaceNotServable`, exit 1, also under `--dry-run`, which lists each as `[LIVE] model call (<system>, <host>)`, or as `[intercepted, not served (no network)]` when replay is sure to answer it without the network); `--permissive` runs the replay, where a call replay does not intercept goes **live**, and reports `model_calls_not_servable` per `gen_ai.system` (ADR-0319); gRPC is not recorded at all | — | — | not controlled; refused by default | `test_unservable_model_surfaces_e2e.py::test_p7_strict_replay_refuses_before_spawning`; `test_unservable_model_surfaces_e2e.py::test_p7_permissive_runs_live_and_reports_it`; `test_unservable_model_surfaces_e2e.py::test_p7_dry_run_lists_the_live_model_call`; `test_unservable_model_surfaces_e2e.py::test_mixed_capsule_names_only_the_unserved_system`; `test_generic_wire_replay_e2e.py::test_recording_off_stores_no_body_and_strict_replay_refuses_as_before` |
| MCP `ClientSession.call_tool` (in-process hook or `nova mcp-proxy`) | full result (proxy: verbatim JSON-RPC envelope) | **Served** — one-to-one; an unmatched call is refused (`--permissive` runs it live only with `--allow-unknown-mutation`: MCP calls count as `unknown`); a `tools/call` sent with the SDK's `send_request` or `request` instead is never served and is handled as an unmatched call (experimental); capture and replay tested with `mcp` 1.30.0, 2.0.1 and 2.4.1, other versions untested; a message written to the transport directly, or an MCP client that is not the Python SDK's session, is not intercepted; `replay.yaml` `tool_overrides` enforced in-process (experimental, ADR-0306); arguments matched after secret redaction, raw-equal records first, so an argument the capsule scanner redacted still matches (experimental, ADR-0306 slice 4) | — | (async by nature) | works today | `test_mocked_replay_contract.py::test_s2_model_tool_model`; `test_mocked_replay_contract.py::test_s4_repeated_identical_calls_consume_distinct_records`; `test_mocked_replay_contract.py::test_s8_missing_tool_record_fails_closed_even_if_the_workload_swallows_it`; `test_mocked_replay_contract.py::test_s13_permissive_refuses_an_unmatched_mcp_call_without_the_ladder_flag`; `test_faithful_requires_evidence.py::test_an_mcp_call_sent_with_send_request_is_never_faithful`; `test_mcp_sdk_versions_e2e.py::test_a_call_below_call_tool_is_refused_and_never_runs`; `test_mcp_sdk_versions_e2e.py::test_a_recorded_json_rpc_error_is_the_sdk_error_again`; `test_tool_overrides_enforced_e2e.py::test_dry_run_report_equals_replayed_behaviour`; `test_slice4_matching_and_echo_contract.py::test_an_mcp_call_whose_argument_the_scanner_redacted_is_served`; `test_slice4_matching_and_echo_contract.py::test_an_unsealed_capsule_matches_exactly_as_before_redact_then_hash` |
| Python function declared with `novafabric.capture.record.tool` (ADR-0306) | one `transport: python` record per call; arguments and result kept only at the `forensic`/`air_gapped` capture level, digests otherwise | **Served** — before the function body runs; one-to-one by name and canonical arguments; JSON-native results up to 1 MiB; an unmatched or unservable call is refused (`--permissive` runs it live only if a ladder flag permits its declared mutation class); `replay.yaml` `tool_overrides` enforced in-process; a boundary that called a model or tool is served too, and the records it wrote are consumed as covered (`*_calls_covered`, slice 4); a record written inside a call certain to be served refuses nothing up front and `--dry-run` lists it `[COVERED by <tool>]` (ADR-0306 r3c) | refused at decoration (generator functions) | served (`async def`) | experimental | `test_python_tool_replay_e2e.py::test_decorated_calls_are_served_and_their_bodies_never_run`; `test_python_tool_replay_e2e.py::test_positional_keyword_and_default_calls_match_and_consume_in_order`; `test_python_tool_replay_e2e.py::test_an_unmatched_call_fails_closed_before_the_body_runs`; `test_python_tool_replay_e2e.py::test_an_unservable_record_fails_closed_naming_the_cause`; `test_python_tool_replay_e2e.py::test_permissive_refuses_an_unmatched_unknown_call_without_the_ladder_flag`; `test_tool_overrides_enforced_e2e.py::test_an_unmatched_intercepted_call_follows_the_owner_rules`; `test_python_tool_replay_e2e.py::test_a_nested_boundary_is_served_and_its_inner_records_are_covered`; `test_echo_and_nested_coverage_e2e.py::test_a_nested_boundary_is_served_and_its_nested_model_call_is_covered`; `test_echo_and_nested_coverage_e2e.py::test_an_unmarked_nested_call_fails_closed`; `test_nested_coverage_upfront.py::test_engine_dry_run_policy_report_and_summary_agree`; `test_nested_coverage_upfront.py::test_missing_ambiguous_or_unservable_ancestry_covers_nothing` |
| Google ADK tool, through the NovaFabric tool plugin (`novafabric.adapters.google_adk.make_tool_plugin`, ADR-0306 slice 3) | one `transport: python` record per ADK tool call (`google.adk.tool` marker, `function_call_id`); arguments and result kept only at the `forensic`/`air_gapped` capture level, digests otherwise | **Served** — through ADK's documented `before_tool_callback` short-circuit, before the tool body runs; one-to-one by the model's `function_call_id` (same name and arguments) or by name and canonical arguments; JSON-native results up to 1 MiB; a call that failed, changed `tool_context.actions` or is long-running is not served; a call whose body made model/tool calls (an `AgentTool` running a sub-agent, which inherits the plugin) is served and the records it wrote are consumed as covered (ADR-0306 r3c); an unmatched or unservable call is refused (`--permissive` runs it live only if a ladder flag permits the class the plugin declares); `replay.yaml` `tool_overrides` enforced; `nova capture python …` capsules (a `make_google_adk_plugin()` capsule is re-run only from a recorded process invocation that passes every guard, ADR-0306 Q7, experimental -- not tested end to end for ADK) | not served (long-running tools) | served (ADK runs every tool on its event loop) | experimental | `test_adk_tool_replay_e2e.py::test_adk_tool_calls_are_served_and_their_bodies_never_run`; `test_adk_tool_replay_e2e.py::test_an_unmatched_adk_call_fails_closed_before_the_tool_runs`; `test_adk_tool_replay_e2e.py::test_the_function_call_id_pairs_identical_calls_by_id`; `test_adk_tool_replay_e2e.py::test_permissive_runs_an_unmatched_tool_live_only_with_the_ladder`; `test_adk_tool_replay_e2e.py::test_a_replay_yaml_allow_false_override_holds_under_permissive`; `test_adk_tool_replay_e2e.py::test_a_adk_call_with_a_nested_record_is_served_and_covers_it`; `test_adk_nested_tool_serving_e2e.py::test_strict_replay_serves_the_agent_tool_and_covers_the_sub_agent`; `test_adk_nested_tool_serving_e2e.py::test_an_unservable_inner_tool_inside_a_served_agent_tool_does_not_refuse`; `test_adk_nested_tool_serving_e2e.py::test_a_record_captured_before_r3c_is_served_without_a_recapture`; `test_adk_nested_tool_serving_e2e.py::test_an_agent_tool_that_is_not_served_runs_nothing_and_fails_closed` |
| OpenAI Agents SDK function tool, through the NovaFabric tool seam (`novafabric.adapters.openai_agents.wrap_tools`, ADR-0306 slice 3) | one `transport: python` record per function-tool call (`openai.agents.tool` marker, the model's `call_id`); arguments and result kept only at the `forensic`/`air_gapped` capture level, digests otherwise | **Served** — by replacing `FunctionTool.on_invoke_tool` on a copy of each tool -- an **undocumented SDK seam**, checked against `openai-agents` 0.17.x only -- so the recorded result is returned before the tool body runs; one-to-one by the model's `call_id` (same name and arguments) or by name and canonical arguments; JSON-native results up to 1 MiB; a call that raised is not served; a call whose body made model/tool calls (`Agent.as_tool`) is served and the records it wrote are consumed as covered (ADR-0306 r3c), unless the agent tool sets `on_stream`, `hooks`, `session`, `previous_response_id` or `conversation_id`, or its sub-run paused for approval (read from the SDK's private `_run_agent_impl` closure and agent-tool state, `openai-agents` 0.24.0; unreadable options are not served); an unmatched or unservable call is refused (`--permissive` runs it live only if a ladder flag permits the class declared in `wrap_tools`); `replay.yaml` `tool_overrides` enforced; tools not passed through `wrap_tools`: next row; `nova capture python …` capsules (a `register()` capsule is re-run only from a recorded process invocation that passes every guard, ADR-0306 Q7, experimental -- not tested end to end for the Agents SDK) | served (`Runner.run_streamed` reaches the same seam) | served (the SDK awaits every tool on its event loop) | experimental | `test_openai_agents_tool_replay_e2e.py::test_agents_tool_calls_are_served_and_their_bodies_never_run`; `test_openai_agents_tool_replay_e2e.py::test_an_unmatched_agents_call_fails_closed_before_the_tool_runs`; `test_openai_agents_tool_replay_e2e.py::test_the_call_id_pairs_identical_calls_by_id`; `test_openai_agents_tool_replay_e2e.py::test_permissive_runs_an_unmatched_tool_live_only_with_the_ladder`; `test_openai_agents_tool_replay_e2e.py::test_a_replay_yaml_allow_false_override_holds_under_permissive`; `test_openai_agents_tool_replay_e2e.py::test_a_agents_call_with_a_nested_record_is_served_and_covers_it`; `test_openai_agents_nested_tool_serving_e2e.py::test_strict_replay_serves_the_agent_tool_and_covers_the_sub_run`; `test_openai_agents_nested_tool_serving_e2e.py::test_a_record_captured_before_r3c_is_served_without_a_recapture`; `test_openai_agents_agent_tool_guards.py::test_an_option_with_an_effect_beyond_the_value_is_an_obstacle`; `test_openai_agents_agent_tool_guards.py::test_options_that_cannot_be_read_are_an_obstacle` |
| OpenAI Agents SDK function tool **not** passed through `wrap_tools` (`@function_tool`, `FunctionTool`) | recorded automatically when `agents` is imported (no code change): one `transport: python` record per call (`openai.agents.tool` marker, `io.novafabric.openai_agents_tool_seam: observed`, `mutation_class: unknown`), same payload and codec rules as `wrap_tools`; agents used as tools (`Agent.as_tool`) are recorded too since ADR-0306 r3c, their sub-run's model and tool calls marked inside the call | **Served** — **served by default** when the record holds a servable result (ADR-0306 r3 amendment, owner decision 2026-11-21; before, these tools were neither recorded nor counted and ran live): the same matcher, codec and refusals as a `wrap_tools` tool declared `unknown`; a capsule whose observed records cannot be served makes a strict replay **refuse to start** (`ToolSurfaceNotServed`, also under `--dry-run`); an unmatched call (e.g. a capsule captured before this, with no tool records) is refused before its body runs; under `--permissive` it runs **live** only with `--allow-unknown-mutation`, counted in `tool_calls_live`; an `Agent.as_tool` call is served like a wrapped one and its sub-run's calls are covered (ADR-0306 r3c; an unservable one refuses a strict replay up front, where before r3c the sub-agent ran with its own calls served); the seam patches the SDK's private `agents.tool._invoke_function_tool_with_metadata` -- **not an SDK extension point**, checked against `openai-agents` 0.24.0 only | — (not exercised by the e2e: `Runner.run` only) | served (the SDK awaits every tool on its event loop) | experimental | `test_openai_agents_unwrapped_tool_e2e.py::test_capture_records_unwrapped_function_tools_as_observed`; `test_openai_agents_unwrapped_tool_e2e.py::test_an_agent_used_as_a_tool_is_a_served_boundary_its_inner_tool_is_covered`; `test_openai_agents_nested_tool_serving_e2e.py::test_a_default_level_capsule_whose_outer_result_is_lost_covers_nothing`; `test_openai_agents_nested_tool_serving_e2e.py::test_an_unservable_observed_agent_tool_refuses_up_front_and_runs_nothing`; `test_openai_agents_unwrapped_tool_e2e.py::test_strict_replay_serves_unwrapped_function_tools_and_never_runs_their_bodies`; `test_openai_agents_unwrapped_tool_e2e.py::test_strict_replay_refuses_to_start_when_unwrapped_results_were_not_recorded`; `test_openai_agents_unwrapped_tool_e2e.py::test_a_capsule_without_tool_records_refuses_strict_and_counts_permissive`; `test_openai_agents_unwrapped_tool_e2e.py::test_wrapped_and_unwrapped_function_tools_one_record_per_call` |
| LangChain / LangGraph tool (`BaseTool`: `@tool`, `StructuredTool`, subclasses), through the NovaFabric tool seam (`novafabric.adapters.langchain_tools.wrap_tools`, ADR-0306 slice 3) | one `transport: python` record per tool call (`langchain.tool` marker, the model's `tool_call_id`); arguments the model sent (injected state, store, runtime and call id left out) and the tool body's result kept only at the `forensic`/`air_gapped` capture level, digests otherwise | **Served** — by a generated subclass of each tool's class, on a copy, that overrides `run`/`arun` and the body hooks `_run`/`_arun` -- **not a LangChain extension point**, checked against `langchain-core` 1.8.3 and `langgraph` 1.2.23 only -- so the recorded body result is returned before the body runs and LangChain still builds the `ToolMessage`; direct `invoke`/`ainvoke` and LangGraph `ToolNode`; one-to-one by the model's `tool_call_id` (same name and arguments) or by name and canonical arguments; JSON-native results up to 1 MiB, and a `ToolMessage` the tool returned itself when every field is JSON (rebuilt with the replayed call's `tool_call_id`, ADR-0306 r3), and a LangGraph `Command` whose `graph`, `goto` (node names) and `resume` are JSON and whose `update` values are JSON or lists of `ToolMessage`s answering the call (rebuilt the same way, ADR-0306 r3b; a `Send` in `goto` or any other update value is not); a `content_and_artifact` tuple is not; a call that raised is not served; a call whose body made model/tool calls (a sub-agent tool, e.g. deepagents' `task`) is served and the records it wrote are consumed as covered (`*_calls_covered`, ADR-0306 r3b, the slice-4 rule); an unmatched or unservable call is refused (`--permissive` runs it live only if a ladder flag permits the class declared in `wrap_tools`); `replay.yaml` `tool_overrides` enforced; tools not passed through `wrap_tools`: next row (`langchain_mcp_adapters` tools are left to the MCP surface); `nova capture python …` capsules, and LangGraph `wrap()` capsules re-run from their recorded process invocation when every guard passes (ADR-0306 Q7, experimental) | — (tools are not streamed) | served (`ainvoke`/`arun`, async tools, `ToolNode` in an async graph) | experimental | `test_langchain_tool_replay_e2e.py::test_langchain_tool_calls_are_served_and_their_bodies_never_run`; `test_langchain_tool_replay_e2e.py::test_a_langgraph_agent_with_a_served_openai_model_replays_faithfully`; `test_langchain_tool_replay_e2e.py::test_an_unmatched_langchain_call_fails_closed_before_the_tool_runs`; `test_langchain_tool_replay_e2e.py::test_the_tool_call_id_pairs_identical_calls_by_id`; `test_langchain_tool_replay_e2e.py::test_permissive_runs_an_unmatched_tool_live_only_with_the_ladder`; `test_langchain_tool_replay_e2e.py::test_a_replay_yaml_allow_false_override_holds_under_permissive`; `test_langchain_tool_replay_e2e.py::test_a_langchain_call_with_a_nested_record_is_served_and_covers_it`; `test_langgraph_adapter_replay_e2e.py::test_wrapped_langchain_tools_are_recorded_and_served_in_an_adapter_capsule` |
| LangChain / LangGraph tool **not** passed through `wrap_tools` (`@tool`, `StructuredTool`, `BaseTool` subclasses run by `invoke`/`ainvoke`/`run`/`arun` or LangGraph `ToolNode`) | recorded automatically when `langchain_core` is imported (no code change): one `transport: python` record per tool body execution (`langchain.tool` marker, `io.novafabric.langchain_tool_seam: observed`, `mutation_class: unknown`), same payload and codec rules as `wrap_tools` (values at `forensic`/`air_gapped` only, digests otherwise) | **Served** — **served by default** when the record holds a servable result (ADR-0306 r3 amendment, owner decision 2026-11-21; round 2 never served these): the same one-to-one matcher, codec and refusals as a `wrap_tools` tool declared `unknown` -- the body never runs; a capsule whose observed records cannot be served (captured below `forensic`, so no result was kept; a failure; a non-JSON result) makes a strict replay **refuse to start** (`ToolSurfaceNotServed`, exit 1, also under `--dry-run`, which lists each as `[NOT SERVED] LangChain tool call` with its reason, and says to capture again); an unmatched call (e.g. a capsule that recorded no tool calls) is refused before its body runs; under `--permissive` an unservable or unmatched call runs **live** only with `--allow-unknown-mutation`, counted in `tool_calls_live` and `replay_contract.tool_calls_live_by_tool`; a round-2 observed record that kept its value is served without a re-capture; `allow: false` refuses an unservable call before its body runs; a record captured without its result is served from the next recorded model request's echo when it has exactly the recorded `result_digest` (`model-request-echo`) -- the result of a run's last tool call never went back to a model, so it is refused with a reason that says so (`result never sent to a model`, also in `replayability.json`, ADR-0306 r3b); a tool whose body made model/tool calls (a sub-agent tool) is served like a nested `record.tool` boundary and what it did is covered, never requested (ADR-0306 r3b), and an unservable record it wrote refuses nothing up front (`[COVERED by <tool>]` in `--dry-run`, ADR-0306 r3c); the seam patches `BaseTool.run`/`arun` and the class defining `_run`/`_arun` -- **not a LangChain extension point**, checked against `langchain-core` 1.8.3 and `langgraph` 1.2.23 only | — (tools are not streamed) | served (`ainvoke`/`arun`, async tools, `ToolNode` in an async graph) | experimental | `test_langchain_unwrapped_tool_accounting_e2e.py::test_capture_records_langchain_tools_that_were_not_wrapped`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_a_forensic_capture_makes_an_unwrapped_tool_record_servable`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_strict_replay_serves_recorded_unwrapped_tool_calls_and_never_runs_their_bodies`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_an_unmatched_unwrapped_call_is_refused_strict_before_its_body_runs`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_strict_replay_refuses_to_start_when_unwrapped_tool_results_were_not_recorded`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_permissive_runs_unservable_unwrapped_tools_live_only_with_allow_unknown_mutation`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_an_r2_observed_record_with_its_payload_is_served`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_a_capsule_without_tool_records_refuses_strict_and_counts_permissive`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_wrapped_and_unwrapped_tools_are_both_served_one_record_per_call`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_an_allow_false_override_stops_an_unwrapped_tool_before_its_body_runs`; `test_langgraph_adapter_replay_e2e.py::test_an_unwrapped_tool_in_an_adapter_capsule_is_served_strict`; `test_langchain_tool_message_results_e2e.py::test_strict_replay_serves_a_real_tool_message_and_never_runs_the_tool`; `test_langchain_tool_message_results_e2e.py::test_a_tool_message_with_a_non_json_artifact_is_not_servable_and_says_why`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_a_default_level_capsule_is_served_from_the_model_request_echo`; `test_langchain_unwrapped_tool_accounting_e2e.py::test_an_echo_that_does_not_match_the_recorded_digest_is_never_served`; `test_tool_result_echo_recovery.py::test_a_digest_mismatch_leaves_the_record_unservable`; `test_langchain_nested_tool_serving_e2e.py::test_strict_replay_serves_the_outer_tool_and_covers_the_sub_agent_calls`; `test_langchain_nested_tool_serving_e2e.py::test_a_default_level_capsule_serves_the_outer_tool_from_the_echo`; `test_langchain_nested_tool_serving_e2e.py::test_a_record_captured_before_nested_serving_is_served_without_a_recapture`; `test_langchain_nested_tool_serving_e2e.py::test_an_unmarked_inner_model_call_fails_closed`; `test_langchain_nested_tool_serving_e2e.py::test_an_unservable_inner_tool_inside_a_served_sub_agent_does_not_refuse`; `test_langchain_nested_tool_serving_e2e.py::test_an_unservable_inner_model_call_inside_a_served_sub_agent_does_not_refuse`; `test_langchain_nested_tool_serving_e2e.py::test_an_outer_call_that_may_run_live_covers_nothing_strict_refuses`; `test_langchain_nested_tool_serving_e2e.py::test_an_outer_call_run_live_makes_its_inner_calls_and_counts_them`; `test_langgraph_command_results_e2e.py::test_strict_replay_serves_the_command_and_reaches_the_same_final_state`; `test_langgraph_command_results_e2e.py::test_a_command_that_cannot_be_rebuilt_is_not_servable_and_says_why`; `test_langgraph_command_results_e2e.py::test_a_default_level_command_is_digested_and_refused_with_the_recapture_hint`; `test_tool_result_last_call_gap_e2e.py::test_strict_replay_refuses_and_names_the_last_call`; `test_tool_result_last_call_gap_e2e.py::test_the_capture_time_summary_names_the_last_call_gap` |
| Pydantic AI function tool, through the NovaFabric tool capability (`novafabric.adapters.pydantic_ai.make_tool_capability`, ADR-0306 slice 3) | one `transport: python` record per tool call (`pydantic_ai.tool` marker, the model's tool call id and the validated arguments); arguments and result kept only at the `forensic`/`air_gapped` capture level, digests otherwise | **Served** — through the library's public `WrapperToolset` around each leaf toolset, before the tool body runs and after approval checks and `before_tool_execute` hooks; one-to-one by the model's tool call id (same name and arguments) or by name and canonical arguments; JSON-native results up to 1 MiB; a tool that raised (`ModelRetry` too) and a tool of a toolset other than `FunctionToolset` or the agent's own is recorded and refused; an unmatched or unservable call is refused (`--permissive` runs it live only if a ladder flag permits the class the capability declares); effects other than the returned value are not reproduced; durable execution is not covered; checked with `pydantic-ai-slim` 2.84.0 only, on `nova capture python …` capsules | served in `run_stream` (tools themselves are not streamed) | served (`async def` tools) | experimental | `test_pydantic_ai_tool_replay_e2e.py::test_sync_and_async_tool_calls_are_served_and_their_bodies_never_run`; `test_pydantic_ai_tool_replay_e2e.py::test_a_call_with_no_recorded_answer_is_refused_before_the_body_runs`; `test_pydantic_ai_tool_replay_e2e.py::test_the_call_id_pairs_identical_calls`; `test_pydantic_ai_tool_replay_e2e.py::test_two_toolsets_with_one_tool_name_do_not_answer_each_other`; `test_pydantic_ai_tool_replay_e2e.py::test_permissive_runs_an_unmatched_tool_only_with_the_ladder`; `test_pydantic_ai_tool_replay_e2e.py::test_a_call_that_cannot_be_served_is_recorded_and_refused`; `test_pydantic_ai_tool_replay_e2e.py::test_record_tool_functions_keep_their_own_surface`; `test_pydantic_ai_tool_seam_probe.py::test_only_the_leaf_seam_keeps_a_toolset_approval_check` |
| Pydantic AI tool of an agent **without** the tool capability | no tool record; the model calls around it are recorded | Not intercepted — runs **live**, except that `MCPToolset` calls reach `mcp.ClientSession.call_tool`, the MCP surface | — | — | not controlled | `test_pydantic_ai_tool_seam_probe.py::test_mcp_tools_reach_the_mcp_client_session` |
| MCP session set-up (server start, `initialize`, `list_tools`) | not recorded as tool calls | Not intercepted — runs **live**: the server is started and receives them, so a `faithful` verdict does not mean the server was not contacted | — | — | not controlled | e2e tests start a real in-memory MCP server during replay; `test_fidelity_corpus.py::test_s15_replay_starts_the_mcp_server_but_sends_it_no_tool_call` |
| Undeclared functions the workload runs for a model (the result goes back as a tool message) | the model's tool choice, and the result as the next request sent it back (`role: tool` message / Anthropic `tool_result` block) | Not intercepted — runs **live** (named in `replay_contract.tool_calls_undeclared`, and the verdict is then never `faithful`, experimental); the result it sends back is compared with the recorded one (redacted digests, by `tool_call_id`): a difference is reported in `replay_contract.tool_result_echo` (report-only, experimental, ADR-0306 D10). The request carrying it is then a changed model request, which fails a strict replay unless `--allow-request-changes`; a capsule that kept no request messages (for the Responses API, one captured before `input` was recorded) reports `not_checked` | — | — | not controlled | `test_undeclared_tools_are_not_faithful.py::test_a_tool_that_ran_live_is_named_and_never_faithful`; `test_echo_and_nested_coverage_e2e.py::test_the_echo_check_of_a_changed_tool_result_is_report_only`; `test_echo_and_nested_coverage_e2e.py::test_a_capsule_without_request_messages_reports_not_checked_never_matched`; `test_slice4_matching_and_echo_contract.py::test_the_echo_check_compares_anthropic_tool_results` |
| HTTP, shell, filesystem, framework-native tools (other than Google ADK tools through the tool plugin, OpenAI Agents function tools, LangChain tools, and Pydantic AI tools) | network/file events, not tool records | Not intercepted — runs **live**; IPv4/IPv6 `connect` calls made on Python sockets by the replayed Python process and of its Python children -- also those whose environment drops the replay's variables, such as MCP stdio servers -- are reported (`network_connections_live`, `network_observation_scope: python-process`), and in a strict replay any such connection past loopback **fails the replay** (divergence `unserved_network`; `--permissive` counts it in `network_connections_unserved`); files are not; child processes are counted and named (`child_processes_spawned`, `child_processes_argv0`), and one that is not observed (a non-Python program) is counted in `child_processes_unobserved` with `network_observation_coverage: partial` (ADR-0319); `--hermetic` (experimental, Linux, ADR-0322) blocks the network of the whole process tree instead (bubblewrap, or Landlock + seccomp where user namespaces are restricted); a `replay.yaml` `allow: false` override on one makes a strict replay refuse to start (`ToolOverrideUnenforceable`, exit 3) | — | — | not controlled | `test_mocked_replay_contract.py::test_s13_network_tool_refused_and_uncontrolled_transports_reported`; `test_mocked_replay_contract.py::test_s13_live_network_from_an_uncontrolled_tool_is_reported_not_blocked`; `test_tool_overrides_enforced_e2e.py::test_strict_replay_refuses_to_start_on_an_unenforceable_override`; `test_unservable_model_surfaces_e2e.py::test_a_child_process_is_counted_and_named_with_a_warning`; `test_child_process_network.py::test_an_mcp_stdio_server_child_is_observed`; `test_child_process_network.py::test_a_non_python_child_is_counted_unobserved_and_the_count_is_a_lower_bound`; `test_hermetic_replay.py::test_hermetic_replay_reaches_no_host_service_from_any_process`; `test_unserved_network.py::test_e2e_strict_replay_fails_on_an_unserved_non_loopback_connection`; `test_unserved_network.py::test_e2e_permissive_replay_counts_it_and_does_not_diverge`; `test_unserved_network.py::test_a_child_process_connection_is_unserved_network_too`; `test_hermetic_replay.py::test_landlock_replay_reaches_no_host_service_from_any_process` |

<!-- END GENERATED: replay-support-matrix -->

### What a mocked replay and a re-run reach

Both `mocked` and `intervention` replays run your program again. Only what is listed as answered or
refused here is stopped from reaching a live service; everything else runs as it would without
replay. The named and refused rows apply in the Python processes that load the replay dispatcher.

| What the re-run does | `mocked` | `intervention` |
|---|---|---|
| A model request on a [served surface](#the-mocked-replay-contract-adr-0300-adr-0304) | answered from the capsule | answered from the capsule |
| A model request with no recorded answer, to a model-API path or a recorded model host | refused (`--permissive` sends it) | refused (`--permissive` sends it) |
| A model request replay cannot recognise (another client, path and host) | **live** | **live** |
| A tool call on an intercepted surface: MCP `call_tool`, `record.tool`, the Google ADK, OpenAI Agents SDK, LangChain and Pydantic AI tool seams | answered or refused (`--permissive` with a permitting `--allow-*` flag runs an unmatched call **live**) | **live**, an MCP tool that is itself an agent included |
| A remote agent through the A2A SDK `BaseClient`, a LangGraph `RemoteGraph`, or an operation of a Bedrock `wrap_client` client that runs an agent, a flow or code | refused | refused |
| Any other MCP request of the Python SDK's `ClientSession`: `initialize`, `send_ping`, `list_tools`, `list_resources`, `list_resource_templates`, `read_resource`, resource subscriptions, `list_prompts`, `get_prompt`, `complete`, `set_logging_level` | **live**, named | **live**, named |
| A smolagents remote code executor (it runs the served code again); a Ray task, actor, actor method call or job submission | **live**, named | **live**, named |
| A known read of a Bedrock `wrap_client` client (`get_…`, `list_…`, `retrieve` and the like); its other calls are refused | **live**, named | **live**, named |
| Anything else: other tools, HTTP and database clients, files, shell, retrievers and other remote components, an A2A transport or the LangGraph SDK client used directly, `boto3` without `wrap_client` | **live** | **live** |

**Named** means the output has a `[LIVE] reached by the re-run` line and
`replay_contract.live_reach` (`intervention.live_reach` in an intervention) lists each name once
(experimental). It does not say what the call changed, and it does not change the fidelity verdict.

A live call that is not named shows, at most, by its address: a connection made by a Python socket
is listed in the network line, and in a strict `mocked` replay one past loopback fails the replay
(`unserved_network`) after it was made. An intervention records only that there was a connection.
Connections native code opens itself, Unix sockets, DNS lookups and programs that are not Python
are not seen as connections. Only `--hermetic` (experimental, Linux) blocks the network.

### What replay does not do today

**Checking evidence is not the same as re-running a workload.** `validate`, `verify`, the
`forensic` check and `diff` work offline and execute nothing from the capsule. `mocked` replay,
and experimental `intervention`, re-execute the workload: they can run external code, access the
network, incur costs and produce side effects. By default neither is a sandbox, and neither is
guaranteed to work offline. `--hermetic` (experimental, Linux) and server replay run the command
in a sandbox.

These limits are stated so you can rely on the parts that do work:

- **Only the surfaces above are controlled.** If a workload's other tools have
  side effects (files, HTTP, databases, shell), a mocked replay repeats them.
  A strict replay *fails* when one of them connects past loopback
  by an IPv4/IPv6 `connect` on a Python socket (`unserved_network`; native connections are not seen), and
  only after the fact: the connection was observed,
  not blocked, so the side effect has already happened.
  Run replays in a sandbox (`--hermetic`, below, blocks the network and makes the
  host filesystem read-only; experimental, Linux) or against test credentials. The `--allow-readonly`,
  `--allow-mutating`, `--allow-external-side-effects` and
  `--allow-unknown-mutation` flags are evaluated by
  `replay/_policy.py:PolicyEvaluator`. Their per-call decisions are shown by
  `--dry-run` (which marks non-intercepted tools `[LIVE]`). Inside a mocked
  subprocess they gate only the intercepted tool surfaces: an unmatched call
  under `--permissive`, and an `allow: true` override (ADR-0306, experimental).
  They never stop a tool on any other surface. `replay.yaml` `tool_overrides`
  (the schema's `{tool_name, allow}` shape or the legacy `action: replay|refuse`
  shape) are enforced on the intercepted surfaces only; on any other surface an
  `allow: false` cannot be enforced, which is why a strict replay refuses to
  start. `--mode intervention` installs no tool dispatcher and enforces no
  override.
- **Bedrock is served for `Converse` / `ConverseStream` through `urllib3` only**
  (experimental). `InvokeModel` and `InvokeModelWithResponseStream`, `aiobotocore`
  (over `aiohttp`) `Converse`, and Bedrock agents (`bedrock-agent-runtime`) are not
  served; an `aiobotocore` `InvokeModel` is untested.
  Not served back byte for byte: the response body is re-serialized (so
  `ResponseMetadata.HTTPHeaders["content-length"]` may differ), Bedrock's random
  `p` padding field on stream events is dropped, and only `date`, `content-type`,
  `content-length`, `connection`, `x-amzn-RequestId` and `x-amzn-ErrorType`
  response headers are recorded. Request `messages` are kept as Bedrock-native
  content blocks, which the model-call schema's `ContentPart` does not describe
  (as for Anthropic's native blocks). Capsules captured before this change hold no
  Bedrock responses: re-capture to replay them. LangChain's `ChatBedrockConverse`
  (with tools, invoke and stream) is tested against the fake server only when
  `langchain-aws` is installed (not a NovaFabric dependency); no capture or replay
  against real AWS has been run yet.
- **Ollama has a dedicated server for `httpx`/`httpx2` clients only** (experimental,
  ADR-0320; any client transport since the ADR-0324 amendment). Ollama chat/generate
  reached through `requests` is served as a generic wire call (ADR-0324). Over
  `aiohttp`, with `NOVA_CAPTURE_LEVEL=forensic`, an Ollama call is served by the generic wire layer
  instead. Through `urllib3` directly it is not answered from the capsule; its recorded
  calls are left unconsumed and a strict replay fails. A body sent with a
  `content-encoding` is recorded without its response. Capsules captured before
  ADR-0320 hold no Ollama responses: re-capture to replay them.
- **Generic wire serving covers `aiohttp` only by opt-in, and not `urllib3` used
  directly** (experimental, ADR-0324). By default an `aiohttp` response body is stored
  only when captured with `NOVA_CAPTURE_LEVEL=forensic`; at any other level the call is
  recorded request-only and refused. Registry model calls made over `urllib3` directly
  (botocore `InvokeModel`) are recorded request-only and refused; gRPC clients are not
  recorded at all. The reported model and token counts are read from Anthropic Messages,
  OpenAI Chat Completions, Cohere v2 chat, Gemini `generateContent` and Gemini Interactions
  API shaped responses; no finish reason is read for either Gemini shape.
  Binary bodies (e.g. the AWS event stream) and `br`/`zstd` streams read over `httpx`
  are not recorded. A capsule recorded before ADR-0324 holds no
  response for these calls: re-capture to replay them. LiteLLM is not tested (not
  installed in the test environment). Any `httpx` client transport is served (above),
  but a `requests` session with its own adapter that does not send through `urllib3`
  (e.g. `requests-mock`) is not: its recorded call is left unconsumed, a strict replay
  fails and `--permissive` does not count it live. The client-level seam relies on
  `httpx`'s `Client._transport_for_url` (private; present in `httpx` 0.28 and `httpx2`
  2.x, pinned by a conformance test).
- **`record.tool` serves declared functions only** (experimental). Undeclared
  functions a model asks the workload to run, framework-native tools (other than
  Google ADK tools through the tool plugin, and Agents SDK and LangChain tools through
  their `wrap_tools`), and anything a served function would have done (files, caches, globals) are not
  replayed; an undeclared function's result is only *compared* with the recorded
  one (the echo check, report-only). With the default capture level the records hold digests only and a
  strict replay refuses them with a re-capture hint. Concurrent identical calls
  pair with records in an unspecified order. By default such a function still runs
  live; `--refuse-undeclared` refuses it instead, see
  [undeclared functions](#undeclared-functions-experimental).
- **The Agents SDK seam depends on private SDK internals** (experimental). It replaces
  `FunctionTool.on_invoke_tool` and re-exposes the SDK invoker's attributes by delegation;
  an SDK release that changes how tools are invoked, rebound or approved can bypass it
  silently — the tool would then run live instead of being served. Re-run the e2e tests
  when upgrading `openai-agents`. After `wrap_tools`, the SDK's `tool.__wrapped__` raises `AttributeError`.
- **The LangChain seam is a generated subclass, not a LangChain API** (experimental).
  It relies on `BaseTool.run` / `arun` reaching the body through `_run` / `_arun` and on
  the `tool_call_id` keyword LangChain passes to `run`; a release that changes either
  can bypass it silently (the tool then runs live). Re-run the e2e tests when upgrading
  `langchain-core` or `langgraph`. `type(tool)` of a wrapped tool is the generated class
  (same name and module; `isinstance` checks still hold). Matching ignores injected
  arguments, so a call with the same model arguments but different graph state is
  served the recorded result. `create_react_agent` is covered by a unit test only.
  Untested: `langchain.agents.create_agent` and its middleware, LangGraph
  `Send`-based tool dispatch, streaming (`astream_events`), concurrent identical calls
  without ids.
- **The ADK tool plugin serves only what it saw, in the order it was placed**
  (experimental). It must be the first plugin: ADK stops at the first plugin that
  answers, so a plugin before it can answer a call this one never records. When it
  serves a call, later plugins' and the agent's own `before_tool_callback`s do not
  run (their side effects are skipped); the after-tool callbacks still run, on the
  served value. A call an agent's own `before_tool_callback` answered at capture is
  recorded as the tool's result. Adapter capsules (`make_plugin()`) are re-run only
  from a recorded process invocation that passes every guard (ADR-0306 open
  question 7, experimental, not tested end to end for ADK).
- **`record.tool` digests are only as safe as secret detection.** Argument and
  result digests are taken over the values after the capsule's secret rules mask
  every detected secret, and replay redacts the live arguments the same way before
  matching (so a redacted argument still matches). A secret the rules miss — a
  short password or PIN — still feeds the digest, which can be confirmed offline by
  guessing; do not decorate tools that take such values at the default capture
  level.
- **Capsules captured before ADR-0304 hold no response for async, streamed or
  Responses API calls** (the hooks wrapped only the sync, non-streaming methods).
  Such a capsule is recognised by the missing `io.novafabric.api_surface` marker
  on its served records (`replay/_contract.py:records_async_and_streamed_calls`):
  its async and `stream=True` calls are refused as `unsupported_surface`, so they
  are never handed another call's record, and a Responses API call finds its
  queue empty. Its sync calls are still served. Re-capture to replay the rest.
- **Recorded model errors need the error detail capture now records.** A
  capsule captured before it (no `io.novafabric.sdk_error`) is refused at the
  failed call (`recorded_error_unreconstructable`); re-capture. A stream that
  raised part-way is replayed as its delivered content, without the closing or
  terminal events capture cannot confirm were delivered, then the exception; a
  Responses API response with `status: "failed"` is returned, as the SDK does.
  An exception class outside the allow-list (e.g. `OAuthError`, a `TypeError`
  from bad arguments) is refused. The
  rebuilt `exc.response` is synthetic: the recorded status, retry/rate-limit
  headers and body, not every header the provider sent. Anthropic errors are
  experimental: they are tested against a stand-in package only.
- **A replayed Responses API stream is rebuilt from the record.** Its events are
  served in the recorded order, but reasoning, hosted-tool and refusal events are not
  served, and ids and timestamps inside the events can differ. See [Responses event
  order](#the-mocked-replay-contract-adr-0300-adr-0304) for when the order is not kept.
- **A streamed response is recorded when the stream ends.** One the workload
  abandons is recorded with what it delivered and flagged
  `extensions["io.novafabric.stream_complete"]: false`; two streams consumed
  interleaved are recorded in the order they ended, which can differ from the
  order they started.
- **Network is reported, not refused -- unless `--hermetic`.** A replay that
  reaches a database or an HTTP API through a tool replay does not intercept
  succeeds; the result names the destinations. Connections made by C extensions
  that bypass Python's `socket` methods, Unix sockets (named as a gap), DNS lookups,
  and connections of non-Python child processes, are not counted; the
  latter are counted as processes (`child_processes_unobserved`,
  `network_observation_coverage: partial`). A process that uses `grpcio` or
  `uvloop` to reach a peer, or loads a native HTTP client (`curl_cffi`, `primp`, `pycurl`, `pyreqwest`, `rnet`, `smithy_http.aio.crt`),
  is named in `network_observation_gaps` (experimental), makes the
  coverage `partial` and keeps the fidelity verdict from `faithful`. On Linux, any other
  [compiled library that can open connections](#unlisted-compiled-libraries) does the same as
  soon as it is loaded (experimental). On other systems what a loaded library imports cannot be
  read, so a compiled module outside the standard library and a short list of known ones does the
  same, whatever it can do (experimental).
- **A request is compared on its model and messages only.** A change to tool
  definitions or sampling parameters is not detected; see
  [changed model requests](#changed-model-requests-experimental) for the rest.
- **Older MCP recordings are lossy** for non-text content. The in-process hook
  now records the whole tool result, as `nova mcp-proxy` does, and mocked replay
  serves it back, `structuredContent` included. A capsule written before this
  holds only `content` (`type`, `text`, `data`) and `isError`, so image
  `mimeType`, embedded resources and `structuredContent` are not served from it;
  capture again to record them.
- **Redact-then-hash has edges.** A recorded argument the capsule scanner
  masked matches the replayed call carrying the real value (since slice 4 for
  MCP, since v0.106.0). It still fails closed as unmatched when the capsule was
  sealed with a non-`mask` strategy override, or when a rule match spans JSON
  syntax (the scanner redacts the record file as text, the matcher redacts
  values). Two different secrets caught by one rule are told apart only by
  recorded order when no record holds the raw value. In v0.105.0 and earlier, a
  redacted MCP argument never matched.
- **Replays do not write lineage edges.** `intervention` and (since ADR-0321)
  `mocked` write a capsule into the replay directory; its `replay_of_run_id`
  becomes a `replayed_from` edge only if that capsule is indexed.
- **The record-versus-replay comparison is the fidelity verdict** (mocked only,
  experimental, ADR-0321): exit code, output stream digests (stdout after the
  declared `volatile-ids/1` rule set), every file effect of the recorded
  workload's Python processes (written, renamed, removed), and call sequences.
  Files touched only by the replay are advisory, and side effects outside the
  filesystem are not compared. For `intervention`, the signals are its own checks and `nova diff`
  on its capsule.

### Hermetic replay (`--hermetic`, experimental, ADR-0322)

*Experimental, Linux only, new in v0.109.0.* `nova replay --hermetic` (mocked mode only) runs
the replayed command and every process it starts inside a sandbox. Two backends
exist (`replay/_hermetic.py`): bubblewrap (`bwrap`), and Landlock + seccomp
(`replay/_landlock_exec.py`; Linux >= 6.7, Landlock ABI >= 4), which needs no user
namespace. `--hermetic-backend auto` (the default) tries bwrap, then Landlock;
`--hermetic-backend bwrap` or `landlock` tries only that one. The bullets below
describe the bwrap backend; how Landlock differs follows them:

- **Network:** a private network namespace with only its own loopback. No IPv4, IPv6 or
  abstract Unix socket connection leaves the sandbox -- host loopback services included
  (a host Ollama, Postgres or MCP-over-HTTP server); a server the workload starts inside
  is reachable from inside. DNS fails fast. Served model and tool calls keep working: they
  are answered in-process, with no socket. **A Unix socket file on a path that stays
  visible is still reachable** -- under `$HOME` or the working directory, for example a
  desktop container engine's or an agent's socket (`hermetic.not_enforced:
  network.unix_visible_paths`). Do not replay an untrusted capsule on an account that has
  such sockets, or use `--hermetic-backend landlock`, which refuses Unix socket creation.
- **What it can read:** `nova replay --hermetic` does not limit reads. The command can
  read any file your user can, except what the masks below hide: it is your own command
  on your own files. A server replay is limited to what its program needs (the server's
  Python installation, system programs and libraries, and the job's directories); see
  [the server administration guide](../ops/server-admin-guide.md).
- **What environment it gets:** `nova replay`, with or without `--hermetic`, passes the
  command **your whole environment, API keys and tokens included**, and adds its own
  `NOVAFABRIC_REPLAY_*` variables; `--hermetic` removes only `SSH_AUTH_SOCK`,
  `DBUS_SESSION_BUS_ADDRESS` and `DOCKER_HOST`. To keep a variable from the command,
  unset it before you run the replay. A server replay passes a fixed list instead (see
  [the server administration guide](../ops/server-admin-guide.md)).
- **Filesystem:** the host tree is read-only; `/run`, `/tmp`, `/var/tmp` and
  `$XDG_RUNTIME_DIR` are empty (the usual places of host Unix sockets such as Docker's
  and D-Bus's; a socket anywhere else stays reachable, see **Network** above). Two places are writable: a private copy of the working directory `nova replay`
  runs in (see [the working directory](#the-working-directory-is-a-private-copy) below)
  and a temporary directory for the replay's own queues and
  event log. The replay result directory is not writable: it is created after the
  command has exited. A write anywhere else fails
  with `EROFS` (or `ENOENT` under a masked directory). There is no flag to make more
  writable. A server replay
  (`POST /v0/replays`, mode `mocked`) runs each job in a new empty directory
  instead, which is removed when the job ends. A working directory that would undo the protection -- `/`, a masked
  directory or one of its ancestors, anything under `/run` -- is refused
  (`check: writable-path`): run the replay from the workload's own directory. An
  adapter capsule is re-run in the directory it recorded, and that directory is
  writable only when you run `nova replay` from it; from anywhere else the replay
  is refused with the same check.
  The fidelity file checks read only the working directory
  (see [file effects](#file-effects)).
  `stdout` and `stderr` are captured as usual. The event log is read back without
  following links, and a log that cannot be trusted (a link in its place, a line
  nested too deeply, an odd ledger) counts as lost lines (`event_log_incomplete`).
- **Processes and environment:** new pid/ipc/uts/user namespaces, no nested user
  namespace, killed with the replay; `SSH_AUTH_SOCK`, `DBUS_SESSION_BUS_ADDRESS` and
  `DOCKER_HOST` are not passed in.

#### The working directory is a private copy

Under `nova replay --hermetic` the command never writes to the directory you run it from.
Before the command starts, that directory is copied to a temporary directory, and the
command works on the copy. What it writes, such as `output/*.json`, is **discarded** when
the replay ends; the fidelity file checks read the copy first, and the result records how
much changed (`hermetic.working_directory_mode: copy-on-write`,
`files_written_in_overlay`, `files_removed_in_overlay`, `files_not_copied`). To keep the
outputs, replay without `--hermetic`.

- Under bubblewrap the copy is mounted at the directory's own path, so relative and
  absolute paths both reach it. Under Landlock nothing can be mounted: the command starts
  *inside* the copy, at another path. A write to an absolute path into the original fails
  (`EACCES`), an absolute read returns the original file, and a relative path leading out
  of the directory (`../data`) does not find what is beside the original.
- Symbolic links are copied as links, never followed: a link that points outside the
  directory still leads to a read-only file. A hard link becomes a separate file, so
  writing it changes nothing elsewhere. Sockets, pipes, devices and unreadable entries are
  left out (`files_not_copied`).
- The copy costs time and disk space. A directory with more than 100,000 files and
  directories or more than 2 GiB of file content, one that holds the temporary directory
  (`TMPDIR`), or one that cannot be copied is refused before anything runs (`check:
  workspace`, exit 5): run the replay from a directory that holds only the workload. A
  dry run does not measure the directory.
- A server replay makes no copy: its job already has a new, empty directory.
- **Project maskers** (ADR-0135): the replayed command cannot change what masks this replay,
  or what a later run in the directory loads. Its `.novafabric/`, the masker modules and the
  modules they import are copied with the rest, so a masker that imports a module only while
  it masks still gets the original. Under Landlock this covers content and names only: the
  command can still change the permissions, ownership and timestamps of the originals (see
  below), for example so that a later run can no longer read them.

**Under Landlock** every TCP connect and bind is denied, loopback included (so a
server the workload starts inside is not reachable either), and seccomp denies UDP,
raw, ICMP, SCTP, MPTCP and Unix socket creation (`socketpair` works only for a connected
stream or sequential-packet pair, not a datagram pair), `listen()`, TCP Fast Open sends and
`io_uring_setup`. Writing, creating and removing files outside the copy of the working directory
and the temporary directory fail. **Metadata changes are not blocked**: the command can
still change the permissions, ownership, timestamps and extended attributes of any file
its user could change, anywhere on the host. Host `/tmp` and `/run` stay readable
(`TMPDIR` points into the replay's temp directory), and a daemonised grandchild can
outlive the replay; the result lists all three in `hermetic.not_enforced`
(`filesystem.metadata`, `filesystem.read_hidden_dirs`, `processes.lifetime`). Server
replays therefore do not use Landlock.

The result carries `hermetic: {enabled: true, mechanism: bwrap, bwrap_version, network:
none, filesystem: read-only, writable_paths: [{role: working_directory, path}, {role:
replay_temp_dir, path}], counting: strace|none, …}` and `nova replay` prints a `hermetic:`
line. Under Landlock, `mechanism` is `landlock`, with `landlock_abi`; both backends
report `enforced` and `not_enforced`. If no backend can be set up -- the platform is
not Linux, `bwrap` is missing or its preflight `bwrap … -- true` fails (an AppArmor
user-namespace restriction, a disabled `kernel.unprivileged_userns_clone`, a container
seccomp profile), and Landlock's self-test preflight fails too (`check: no-backend`,
with every attempt) -- or the one backend `--hermetic-backend` names is unavailable,
the replay is refused before anything runs: `status: aborted`, `error.type:
HermeticUnavailable` with the failed `check`, exit **5**, also under `--dry-run`. It
never runs un-isolated under `--hermetic`.

**Platform note: bwrap needs unprivileged user namespaces.** Ubuntu 23.10 and later
restrict them with AppArmor (`kernel.apparmor_restrict_unprivileged_userns=1`, the
default on 24.04). There, a process whose AppArmor profile does not allow `userns`
cannot build the sandbox. An unconfined login or SSH shell is such a process.
The bwrap preflight then fails (its `stderr` reads, for example,
`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`), and `--hermetic`
falls back to the Landlock backend; `--hermetic-backend bwrap` is refused with exit 5.
Neither case is downgraded to an un-isolated run. A process confined by a profile that does allow
`userns` (some desktop applications' terminals) is not affected. To allow bwrap, an
administrator can give it its own AppArmor profile. This changes the host's security
policy; it is an admin action, not something `nova` does. For example, put this in
`/etc/apparmor.d/bwrap`:

```text
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,

  include if exists <local/bwrap>
}
```

Then load it with `sudo apparmor_parser -r /etc/apparmor.d/bwrap`. Note that this lets
*any* user run `bwrap` to create user namespaces; see Ubuntu's documentation on
unprivileged user namespace restrictions before you choose this over leaving
`--hermetic` unavailable. Setting `kernel.apparmor_restrict_unprivileged_userns=0`
lifts the restriction for every program and is broader still.

Counting from outside the process (ADR-0367, bubblewrap only): when `strace` is
installed, it runs outside the sandbox and `connections_blocked` is the number of
IPv4/IPv6 `connect()` calls, by any process of the replay, that failed with `ENETUNREACH`,
`EHOSTUNREACH`, `EACCES` or `EPERM` (`counting: strace`). `EINPROGRESS` (still under way)
and `ECONNREFUSED` are not counted, so a connection to a host loopback service, which
meets the sandbox's own empty loopback, is not in the count. A blocked UDP `sendto` /
`sendmsg` without a `connect` is not counted either: only `connect()` is traced. Without
a `strace` that can trace the sandbox (none installed, or ptrace denied), and under Landlock, `counting` is `none` and `connections_blocked` is `null` --
not measured, never 0. `unix_connects_outside` and `writes_blocked` stay `null`. The
in-process observers still report the attempts they see. Verified as root on a disposable
Ubuntu 24.04 VM only: an unprivileged `bwrap` cannot bring up the loopback in its network
namespace there (`Failed RTM_NEWADDR: Operation not permitted`), so such hosts use Landlock.

**What the hermetic tests ran on** (recorded 2026-12-23, source of commit `56c6c6295`):

| Backend | Where | Kernel | Result |
|---|---|---|---|
| bubblewrap + `strace`, **as root** | the `integration` job of `ci.yml`, GitHub `ubuntu-24.04` runner image 20261129.29.1 | `7.0.0-1020-azure` (from the image's published software list) | `tests/replay/test_hermetic_replay.py`: 31 ran, 0 skipped. A skip fails the job. |
| Landlock + seccomp, unprivileged | an Ubuntu 24.04 VM without bubblewrap | `7.0.0-1021-aws` | the four `tests/replay/test_hermetic_*.py` files: 113 passed, 8 skipped. The 8 are the tests of `test_hermetic_replay.py` that need bubblewrap. |

This record does not cover an unprivileged bubblewrap run, or any other kernel. Where
bubblewrap cannot start, its end-to-end tests are skipped, so a green test run by itself
does not show that they ran: read the skip count. The pytest header of a run names its
kernel (`kernel: Linux …`).

Not yet (planned, ADR-0322): keeping the files a replay wrote, and a fidelity
`isolation` check. Under
bwrap, a Unix socket under a path that stays visible (for example in `$HOME` or the
working directory) remains connectable.

## Related commands

| Command | Purpose | Maturity |
|---|---|---|
| `nova replay --dry-run` | Shows what would run, with the policy decision for each recorded tool call | works today |
| `nova replay-equivalence` | Compares two tool-call trajectories (`set`, `ordered` or `edit` match) and labels each divergence `dropped`, `added` or `changed` (`replay/equivalence/`) | experimental |
| `nova session replay` | Replays the members of a session in sequence. A turn's `reproduced` status does not compare its output; a `mocked` turn also reports a `fidelity` verdict, and `--require-faithful` gates on it | experimental |
| `nova evidence attest-replay` | Replays the run and writes a signed re-performance attestation | experimental |

## Read next

- [The lineage graph](lineage-graph.md): how `replayed_from` edges link runs.
- [Concepts › Replay Modes](../concepts.md#replay-modes)
