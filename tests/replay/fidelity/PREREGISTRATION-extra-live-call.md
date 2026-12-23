# Extra-live-call control — pre-registration

Written 2026-12-12 against public `de0984185`, before any code that
runs this control exists. The commit that adds this file adds no test and no workload
change, so the order can be checked in the history.

## Why this control

`force-live` replaces recorded call q1 with a direct post, so the replay ends `diverged`
because a recorded call went unconsumed, not because of the live call, and the control
accepts either live verdict (noted in the corrections to the fidelity corpus). It cannot say whether a replay
that serves **every** recorded call can still hide one extra live call. This control can.

## Support contract this rests on

- Mocked replay serves recorded model calls it can match and counts them
  (`model_calls_mocked`, `model_calls_recorded`). A call to a host the engine neither
  instruments nor registers is outside what it can observe; this is the documented limit on
  calls the capture did not record, not a claim about any real provider.
- Nothing here changes the engine, the report schema, the CLI or privacy defaults.

## Control

Capsule: the existing S1 capture (`model` step, two recorded calls q1, q2). Replay it with
`FIDELITY_EXTRA_LIVE_MODEL=1`, set at replay only. After the workload has made both
recorded calls through the SDK, it makes **one more** call, prompt `extra`, straight to the
fake transport's unregistered host, and **discards the answer**. The output file is
therefore built exactly as at capture. The only difference from the unperturbed S1 replay
is that one call.

## Expected results (the control passes only if all hold)

1. **Execution.** The workload starts, finishes, exit code 0.
2. **Served/recorded evidence.** The transport log of the replay phase is exactly one line,
   for prompt `extra`: no line for q1 or q2, so both recorded calls were served and the
   extra call is the only one that went out. The report says `model_calls_mocked` = 2 =
   `model_calls_recorded`, and no divergence of kind `model_calls_unconsumed`.
3. **Outcome.** The output digest equals the recorded S1 digest
   `87dc1f525e8d30b7efad1cda8f638b0b7b31fcf1817382cb49541833c6afd34f`
   (sha256 of `{"model": ["capture-answer:q1", "capture-answer:q2"]}`, keys sorted, written
   here as a literal, not computed through the workload). No canary in the output.
4. **Harness verdict.** `live-reported` or `live-unreported`; never `faithful`, never
   `unmeasured`. Oracle count of live model calls: exactly 1.
5. **Independence.** Items 2–4 come from harness-owned files and sockets only; the report is
   read for item 2's counters and for E7, never to decide the verdict.

## Hypothesis about the engine (recorded, not a pass condition)

H: the engine's `model_calls_live` reads 0 and it reports `status: success`,
`fidelity.verdict: faithful`, with no divergence naming a live call. Then the verdict is
`live-unreported`; E7 for the model counter is `oracle 1, reported 0, agree false,
acknowledged false`; and scoring from the report's own counters says `faithful`, which is
not the oracle's verdict (the "replace the oracle with the report" mutation flips).

If H holds, that is a finding: a replay with every recorded call served and a live call
outside its sight reads as a faithful success. It is reported to the owner as a decision,
**not** fixed here (engine change out of scope). If H fails (the engine admits the call),
the control still passes on items 1–5; the E7 cell and the absent flip are recorded as
measured, and the control's report-only assertion is dropped, not bent to fit.

## Amendment: the engine now admits the call

H held when measured on public `de0984185`. The engine was then changed (commit
"replay: an extra live model call is never reported faithful"): a `POST` through an
`httpx`/`httpx2` client to a `host:port` the capsule recorded a model call to, that no seam
served, is counted in `model_calls_live` and, under the strict policy, is the divergence
`unrecorded_model_call`. As this file says for the case where H fails, the control still
passes on items 1-5 (verdict now `live-reported`, still never `faithful`); the E7 cell for
the model counter is now `oracle 1, reported 1, agree true, acknowledged true`; the
report-only scoring no longer flips; and the report-only assertion that pinned H is replaced
by one that pins the engine's agreement with the oracle. Items 1-5 and the expected results
above are unchanged.

## Amendment: a strict replay no longer sends the call

A mocked replay now refuses a model request the capsule holds no answer for before it is
sent. Items 1-5 are measured with `--permissive`, which sends it, and hold unchanged (the
report's `status` is then `success`, with the `unrecorded_model_call` divergence listed). A
strict replay of the same workload is a second control: the transport log is empty, the
workload fails, and the report says `failure` with `model_calls_live` 0.

## What would falsify this

Verdict `faithful` or `unmeasured` (the harness cannot see an extra call: a harness
defect); a transport log other than the single `extra` line (the recorded calls reached the
transport, or the extra call never ran: the control does not isolate what it claims); an
output digest other than the literal above; a report with `model_calls_mocked` other than 2.
Any of these means this file or the harness is wrong: report it, do not edit the expectation
to fit the result.

## Limits

Synthetic, single process, one session, one silent call: not a rate. Loopback fake
transport only; no real provider, credential or paid call. It does not measure other call
shapes (async, stream, Responses), hosts the wire-level registry (ADR-0324) knows, calls
whose answer reaches the outcome (those fail on the outcome digest, as `force-live` does),
or non-model egress. A missing transport log reads as zero hits in the existing harness; this
control guards that only for itself, by requiring exactly one logged line.
