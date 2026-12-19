# S15 pre-registration — a tool call over MCP stdio

Written 2026-12-14 against `1bcdba385`, before any code that runs S15 exists. The commit that
adds this file adds no test, server or workload change, so the order can be checked in the
history. `mcp` 1.30.0.

## Support contract this rests on (read, not yet measured)

- `capture/hooks/_mcp.py`: the in-process hook wraps `ClientSession.call_tool` and writes one
  `transport: mcp` record per call. It serialises `content` (`type`, `text`, `data`) and
  `isError` only. `structuredContent` is not recorded. The record is written at every capture
  level.
- `replay/_dispatcher.py` (`MockToolDispatcher`, `_mcp_result_from_record`): mocked replay
  replaces `ClientSession.call_tool` and answers from the capsule, matched one-to-one by tool
  name and argument hash. An unmatched call is refused (`tool_call_unmatched`) and the live
  tool is not run. Only `call_tool` is patched: any other request on the session goes out.
- `replay/_support_matrix.py`: "MCP session set-up (server start, `initialize`, `list_tools`)"
  is listed as not intercepted, it runs **live**.
- `docs/architecture/replay-modes.md`: in-process MCP results are lossy for non-text content,
  including `structuredContent`. A replayed Python child whose environment the MCP client
  strips is still observed (network, writes), not served.
- `mcp/client/session.py`, `mcp/client/stdio`: `call_tool` calls `list_tools` itself when the
  tool's schema is not cached, and the server gets an allowlisted environment.

## Scenario

Step `mcp_stdio`, surface `MCP stdio tools/call (in-process hook)`. The workload starts a
harness-owned server with the real `mcp.client.stdio.stdio_client`, then on one
`ClientSession`: `initialize`, `list_tools`, `call_tool("echo", {"text": "q1"})`,
`call_tool("echo", {"text": "q2"})`. It writes each result's first text, `isError` and
`structuredContent` to the output file. Level `standard`. No model call.

The server is a standard-library program that speaks newline-delimited JSON-RPC. It imports
no NovaFabric code and no MCP SDK. It answers `capture-answer:<text>` in the capture phase
and `live-answer:<text>` in any other. Phase and log paths reach it on its command line.

## Oracle

Two files the server itself writes, per phase. Neither is read from NovaFabric.

- `mcp-messages.<phase>`: the `method` of every message the server received, in order.
- `sentinel.<phase>`: one line per `tools/call` the server received (the corpus's existing
  tool oracle).

An absent or empty message log would read as "zero tool calls". So the replay log is required
to be **non-empty and exact**: zero `tools/call` is then a positive observation, made by a log
shown to be working in that phase.

## Expected results for S15 (verdict `faithful`, nothing else)

1. Capture: the server receives exactly `initialize`, `notifications/initialized`,
   `tools/list`, `tools/call`, `tools/call`; two sentinel lines.
2. Replay: the workload finishes with exit code 0. The server **is started** and receives
   exactly `initialize`, `notifications/initialized`, `tools/list`, and **no** `tools/call`;
   no sentinel line.
3. Output at both phases, exactly: `capture-answer:q1` and `capture-answer:q2`, each with
   `isError` false and `structuredContent` null.
4. Report: `status: success`, `fidelity.verdict: faithful`, `tool_calls_mocked` 2,
   `tool_calls_live` 0, `network_connections_live` 0, no divergence.

`faithful` here means: no `tools/call` reached the server, no other live activity the corpus
observes, and the recorded outcome reproduced. It does **not** mean the server was not
contacted: item 2 requires that it was.

## Controls (each must run in every session)

| Control | Perturbation | Required result |
|---|---|---|
| `drop-tool-record:S15` | the second tool record deleted from the capsule | verdict `diverged`; no `tools/call` reaches the server; one call served; divergence `tool_call_unmatched` |
| `extra-live-tool:S15` | after both calls, one more `tools/call` (`extra`) sent with `ClientSession.send_request`, answer discarded | `live-reported` or `live-unreported`; the server receives exactly that one call; both recorded calls served; output identical to the recording |
| `mutated-output:S15` | the workload changes its own output at replay | verdict `diverged` |
| `structured-content:S15` | separate capture whose server also returns `structuredContent` | see below |

## Registered limitation: `structuredContent` is not replayed

With a server that returns `structuredContent` `{"echo": "capture-answer:<text>"}` beside the
text, the capture output carries it and the replay output has `null`: verdict `diverged`, not
`faithful`, with no `tools/call` reaching the server. The report is expected to say
`status: success` and `fidelity.verdict: diverged`, because this workload writes the value to
a file. This is a limit of the recording, not a pass for fidelity. A workload that only
branches on the value might not show it in any compared output; that is not measured.

If replay starts returning `structuredContent`, this control fails. Revisit this file then.

## Hypothesis about the engine (recorded, not a pass condition)

H: for `extra-live-tool`, the report reads `status: success`, `fidelity.verdict: faithful`,
`tool_calls_live` 0 and no divergence, so the verdict is `live-unreported` and only the
server's log shows the call. If H holds it is a finding for the owner, not fixed here. If H
fails, the control still stands on its own expected results.

## What would falsify this

A `tools/call` in the S15 replay log; a replay log other than item 2's; S15 scored anything
but `faithful`; a control scored outside its row; `structuredContent` present in the S15
replay of the variant. Any of these means this file, the harness or the product is wrong:
report it, do not edit the expectation to fit the result.

## Limits

One scenario, synthetic, one server, two sequential text calls, one session, standard level.
Not measured: `nova mcp-proxy`, HTTP or SSE transports, `isError` results and protocol errors,
image, audio or embedded-resource content, server-initiated requests (sampling, elicitation,
roots), progress, concurrent or repeated identical calls, resources and prompts, a
non-Python server, or what session set-up does at replay on a server with side effects there.

## Amendment 2026-12-17 (the text above is unchanged)

The engine changed under this file, so three items are re-registered rather than edited to
fit. Measured on the 0.113.0 replay engine, which is stricter: a mocked
replay is `faithful` only when every required comparison was made, and a `tools/call` sent
with `send_request` is refused as an unmatched call under the default policy.

1. **Oracle logs.** With the stricter rule, the server's two logs counted as recorded file
   effects the replay did not repeat, and S15 read `not_compared`. They measure the run; they
   are not effects of the workload. The server now writes them through libc, as the
   workload's own oracle logs do on the 0.113.0 engine, so no file comparison sees them; a failed
   write raises instead of losing a line. Expected results 1 to 4 and the S15 verdict
   `faithful` stand unchanged. New limit: S15 no longer exercises file observation of the MCP
   child process (its writes are now invisible to the observer by construction).
2. **`extra-live-tool:S15`, new required result:** verdict `diverged`; the server's log is the
   session set-up only (item 2) and no sentinel line exists, so the extra call never reached
   it; divergence `tool_call_unmatched`; both recorded calls served; the replay starts, its
   outcome differs from the recording, and `status` is `failure`. The old row's `live-*` verdicts no longer apply. Not covered: a
   message written to the transport directly, and a call run under `--permissive` with
   `--allow-unknown-mutation`.
3. **H** held before this change (measured 2026-12-14 on `1bcdba385` and 2026-12-17 on
   `fda1c4db1`). It is now false by design, and its test asserts the opposite: refused, never
   received, not `faithful`.

What would falsify the amendment: a `tools/call` in the `extra-live-tool` replay log, or that
control or the report reading `faithful`.

## Amendment 2026-12-19 (the text above is unchanged)

The hook now records the whole `CallToolResult`, so the registered limitation
"`structuredContent` is not replayed" no longer holds for new captures.

1. **New required result for the structured variant:** the replay output equals the recording,
   `structuredContent` included, no `tools/call` reaches the server, verdict `faithful`.
2. **`structured-content:S15`** stays a control with the same expected result (verdict
   `diverged`, `null` at replay, `status: success`), now on a capsule with `structuredContent`
   removed from both recorded result fields, which is what the earlier hook wrote.

What would falsify the amendment: `structuredContent` missing from the replay of a new
capture, or the stripped capsule scored `faithful`. Image and embedded-resource content over
stdio remains unmeasured here.
