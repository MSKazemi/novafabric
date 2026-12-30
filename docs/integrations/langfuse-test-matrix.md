# What is tested about NovaFabric with Langfuse

**Status: experimental**, as is [the integration](langfuse.md). This page lists what was tested
about privacy, separation of projects, reliability and performance, and what was not.

| Status | Meaning |
|---|---|
| live run | A check of [the live script](../../integrations/langfuse/README.md) printed `PASS` against a self-hosted Langfuse 4.104.0; see [the recorded run](#the-recorded-run) |
| measured | [The overhead measurement](../../integrations/langfuse/README.md#measure-the-overhead) of 2026-12-24, on one machine |
| offline test | A test in this repository, against a stand-in receiver or none. It says nothing about how Langfuse behaves |
| untested | Nothing here shows it. Do not rely on it |

All runs and data are made up. Langfuse Cloud was not tested in any row.

## Privacy

| Claim | Status | Evidence |
|---|---|---|
| No prompt, response, tool argument, tool result or planted token arrives in Langfuse with the export | live run | `no-content` |
| A credential planted in any field of a capsule does not leave. Names of agents, tools and models **are** sent, with whatever is written into them | offline test | [`test_no_field_of_a_capsule_carries_a_key_or_content_out`](../../tests/interop/test_langfuse_privacy.py) |
| The key you pass is in no log, result or delivery receipt | offline test | [`test_the_credential_reaches_no_log_result_or_receipt`](../../tests/interop/test_otlp_delivery.py) |
| Delivery needs `https` (or this machine) and a listed host; redirects and proxy variables are not used | offline test | [`test_a_destination_must_be_allowlisted_and_use_tls`](../../tests/interop/test_otlp_delivery.py), [`test_a_redirect_is_not_followed`](../../tests/interop/test_otlp_export.py), [`test_proxy_variables_are_not_used`](../../tests/interop/test_otlp_export.py) |
| Importing scores keeps no comment | live run | `scores` |
| The experimental [observations reader](langfuse-import.md) takes no prompt or completion that Langfuse holds into the capsule, and keeps no key | live run | `import` |
| A key in a score file, or in spans of Langfuse's SDK, is not stored | offline test | [`test_no_field_of_a_score_carries_a_key_or_content_in`](../../tests/interop/test_langfuse_privacy.py), [`test_no_field_of_an_sdk_export_carries_a_key_in`](../../tests/interop/test_langfuse_privacy.py) |
| No other part of NovaFabric calls the exporter, so nothing is sent unless you call it | offline test | [`test_no_other_part_of_novafabric_calls_the_exporter`](../../tests/interop/test_langfuse_privacy.py) |
| What Langfuse's own SDK sends from the same agent is limited by NovaFabric. It is not: that SDK sends what it observes | untested | — |

This page is about what crosses to Langfuse. What a capsule itself stores is described in
[the architecture](../architecture.md).

## Tenants

A tenant here is a Langfuse project, or a credential of a `nova serve` server.

| Claim | Status | Evidence |
|---|---|---|
| With the project id as the user name, a key of another project is refused and not retried | live run | `two-projects` |
| The same run exported to two projects stays apart | live run | `two-projects` |
| A score file that holds two projects is refused until you name one | live run | `two-projects` |
| The observations reader, told which project to expect, refuses a trace of another | live run | `import` |
| Each export queue sends its own capsules with its own credentials | offline test | [`test_each_queue_sends_only_its_own_capsules_with_its_own_credentials`](../../tests/interop/test_otlp_delivery.py) |
| Spans sent to `nova serve` under another credential, with the same trace id, join nothing | offline test | [`test_the_same_trace_id_from_another_credential_joins_nothing`](../../tests/serve/test_otlp_trace_identity.py) |
| NovaFabric decides who may export a capsule. It does not: whoever can read the capsule and holds a key can | untested | — |
| Users, roles and organisations inside Langfuse | untested | — |

## Reliability

| Claim | Status | Evidence |
|---|---|---|
| While Langfuse is down three attempts fail and the receipt says so; sent again, the run is there once | live run | `server-down`, `retry-after-down` |
| A resend after a lost answer is one trace, and one row per call once ClickHouse has merged | live run | `lost-answer` |
| A wrong key is reported as rejected and not retried | live run | `wrong-key` |
| The observations reader reads a trace whole, also one observation a page. A read of a successful run that was cut after one page is a `partial` run | live run | `import` |
| The observations reader refuses a wrong key, and says a trace that does not exist has nothing to import | live run | `import` |
| Importing the same trace again, or after more of it arrived, writes another capsule and leaves a sealed one unchanged | offline test | [`test_a_later_import_of_the_same_trace_leaves_the_sealed_capsule_unchanged`](../../tests/interop/test_langfuse_import.py) |
| Retries are bounded, and a long `Retry-After` is cut to 30 s | offline test | [`test_retries_stop_at_max_attempts`](../../tests/interop/test_otlp_delivery.py), [`test_retry_after_is_honoured_up_to_thirty_seconds`](../../tests/interop/test_otlp_delivery.py) |
| A receiver that answers a byte at a time does not hold the export | offline test | [`test_a_receiver_that_answers_a_byte_at_a_time_does_not_hold_the_export`](../../tests/interop/test_langfuse_privacy.py) |
| Too many spans, a too large request and a too large score file are refused | offline test | [`test_too_many_spans_are_refused_before_sending`](../../tests/interop/test_otlp_export.py), [`test_a_request_over_the_size_limit_is_refused_before_sending`](../../tests/interop/test_otlp_export.py), [`test_reader_refuses_oversize_and_non_file`](../../tests/interop/test_langfuse_scores.py) |
| The queue never holds more than its bound, and parallel `drain()` calls send each capsule once | offline test | [`test_parallel_submits_never_pass_the_bound_of_the_queue`](../../tests/interop/test_langfuse_concurrency.py), [`test_parallel_drains_send_each_capsule_once_and_keep_one_receipt_each`](../../tests/interop/test_langfuse_concurrency.py) |
| Runs exported at the same time, one of them several times over, arrive whole and apart | live run | `concurrent-export` |
| Fan-out: a run of 1,000 model calls arrives whole, each call under the one root | live run | `fan-out` |
| Two imports of one score file at the same time add each score once, where the capsule directory can be locked with `flock` (not on NFS or Windows) | offline test | [`test_two_imports_of_one_file_at_once_add_each_score_once`](../../tests/interop/test_langfuse_concurrency.py) |
| With Langfuse out of reach, an agent that its SDK traces still runs, and its capsule verifies | live run | `coexist` |
| A trace deleted in Langfuse leaves the capsule whole. Exporting again brings the trace back, and removing the capsule does not remove it | live run | `deletion` |
| A span of an imported capsule says so when exported, so that a copy that went round is visible | offline test | [`test_every_span_of_an_imported_capsule_says_it_was_imported`](../../tests/interop/test_otlp_export.py) |
| Exporting a run that Langfuse's SDK already traced into the same project adds no duplicate. It will: do not do it | untested | — |
| Langfuse's data retention policies (an Enterprise Edition feature when self-hosted) | untested | — |
| A real server's rate limit (429) and server errors | untested | — |

A deletion in Langfuse is therefore not final while somebody can still export the capsule. To erase
data for good, delete it in Langfuse and do not export it again.

## Performance

No number here is a limit or a promise; each comes from one machine.

| Claim | Status | Evidence |
|---|---|---|
| Time, processor time and memory to export runs of 10, 100 and 1,000 model calls | measured | [table](../../integrations/langfuse/README.md#measure-the-overhead) |
| A 50-call workload run plain, with Langfuse's SDK, under `nova capture` and with both | measured | [table](../../integrations/langfuse/README.md#measure-the-overhead) |
| Export over a real network | untested | — |
| A Langfuse server under load from many senders | untested | — |
| Speed of the score import and of the OTLP import | untested | — |
| Runs of more than 1,000 calls | untested | — |

## The recorded run

On 2026-12-30 [the live script](../../integrations/langfuse/README.md) ran against a self-hosted
Langfuse 4.104.0 on one Linux machine (AMD Ryzen 5 PRO 4650U), with NovaFabric built from
source. All 24 checks passed. These are the `PASS` lines it printed, with four of its `NOTE`
lines:

```text
PASS  pinned: the running containers are the pinned images, and Langfuse has the version
PASS  wrong-key: a wrong key is reported as rejected and is not retried
PASS  answers: Langfuse refuses bad requests with the answers the offline tests use
PASS  accepted: Langfuse's own answer to an export is read as accepted, at the first attempt
PASS  run-and-calls: the run and its model and tool calls arrive, typed, named and nested
PASS  timings: start and end times arrive to the millisecond
PASS  status: the failed run and its failed calls are errors, and nothing else is
PASS  tokens: model names and token counts arrive, and a call without counts shows none
PASS  cost: Langfuse prices the tokens itself; the exporter sends no cost
PASS  metadata: the run id, mapping version and exporter's name arrive as metadata
PASS  no-content: no prompt, completion, tool argument, tool result or token arrives
PASS  server-down: while Langfuse is down, three attempts fail and the receipt says so
PASS  retry-after-down: sent again once Langfuse is back, the run is there once, not twice
NOTE  lost-answer: before ClickHouse merges the copies, the API lists 6 rows for 3 calls
PASS  lost-answer: a resend after a lost answer is one trace, and one row per call once merged
PASS  one-trace-per-run: the project holds one trace with one root per run, and nothing else
PASS  receipts: each receipt names the run, the request, the destination and the span count
PASS  prompt-link: a run of Langfuse's own SDK, imported, states the prompt version it used
NOTE  import: the SDK's trace: 3 observations, run success, reasons []
PASS  import: traces read through the observations API are imported, without their content
PASS  scores: scores made in Langfuse, exported and imported, are the same, once, unverified
PASS  coexist: an agent traced by Langfuse's SDK under nova capture: a trace and a capsule
PASS  two-projects: a key of another project is refused, and the scores of two are not mixed
NOTE  concurrent-export: 9 exports of 6 runs at once
PASS  concurrent-export: runs sent at once, one of them more than once, arrive whole and apart
PASS  fan-out: a run of 1,000 model calls arrives whole, each under the one root
NOTE  deletion: gone from the API after 6 s
PASS  deletion: a trace deleted in Langfuse leaves the capsule whole; sent again it is back
```
