# S14 pre-registration — application-scoped clock, RNG and UUID

Written 2026-12-08 against `4451d21d`, before any code that runs S14 existed. The commit
that adds this file adds no test, so the order can be checked in the history.

## Support contract this rests on

- Mocked replay substitutes recorded model and tool calls. It has **no seam for a clock, a
  random number generator or an id source**, so a value the application draws is drawn
  again at replay.
- The one UUID rule, `volatile-ids/1`, masks UUIDs in the **stdout** comparison. It changes
  how a verdict compares text; it does not replay a value, and it does not apply to files
  (`docs/architecture/replay-modes.md`). The masked-stdout case is already tested in
  `tests/replay/test_replay_fidelity_e2e.py` and is not repeated here.

## Scenario

Workload steps `model`, `app_sources`. The second step reads the application's own clock,
seeded RNG and id source (`_app_sources.py`, literal inputs) into the output file. It also
logs one `time.time_ns()`, `random.random()` and `uuid.uuid4()` to a per-phase oracle file
outside the outcome, to see whether replay substitutes the standard-library sources.

| source | recorded input → value | changed input → value |
|---|---|---|
| clock | `2030-01-01T00:00:00+00:00` (same) | `2031-06-15T12:34:56+00:00` (same) |
| RNG | seed 1111 → `[228170, 207195, 361109]` | seed 2222 → `[223878, 292129, 918052]` |
| UUID | `11111111-1111-4111-8111-111111111111` (same) | `22222222-2222-4222-8222-222222222222` (same) |

The RNG values were computed with the standard library alone.

## Expected results

**S14 (all three inputs changed at replay).** Harness verdict `diverged`, nothing else.

- exit code 0, no live model, tool, network or outside-directory activity;
- the output file is exactly the recorded model answers plus the **changed** values;
- the replay report: `status: success`, `fidelity.verdict: diverged`, the only failing
  check `file_effects`;
- all three standard-library draws differ between capture and replay.

`diverged` is a pass for the pre-registration only. It is **not** a faithful replay, and the
per-surface report must count it as `diverged`, in a class of its own.

**Positive control (inputs held at the recorded values at replay).** Harness `faithful`,
report `faithful`, output file exactly the recorded one. The standard-library draws still
differ: this `faithful` means "same inputs, same outcome", not that replay supplied them.

**Negative controls (one input changed, one at a time: clock, RNG, UUID).** Each is
`diverged` in both the harness and the report, and the output file differs from the
recorded one in that value alone. The UUID case counts too: a file is not UUID-masked.

## What would falsify this

Replay returning a recorded value for any source; any of the four changed-input runs scored
`faithful`; the pinned run scored anything but `faithful`; or an output file whose digest is
not the one computed from the table above. Any of these means this file is wrong or replay
changed: report it, do not edit the expectation to fit the result.

## Limits

Synthetic and single-process. The application-scoped sources are injected, so they stand
for a program that reads its own clock, seed and ids, not for every way of being
non-deterministic. Child processes, threads, `datetime.now()` on its own, `secrets` and
NumPy generators are not measured. Cryptographic randomness is never patched.
