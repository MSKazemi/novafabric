# Pre-execution refusal versus post-start failure — pre-registration

Written 2026-12-12 on top of `task/replay-59-extra-live-call` (public `93bd7b87c`), before
any test or classifier change for this slice exists. The commit that adds this file adds no
test and no code, so the order can be checked in the history.

## Why this control

`classify()` returns `refused` when a replay had no live activity, did not reproduce the
outcome and the report does not claim success. It never looks at `replay.started`. So two
different events get one label:

- **pre-execution refusal**: the engine declined to run the workload (the harness marker
  `start replay` never appeared; S9 is the corpus example). The workload executed nothing.
- **post-start execution failure**: the workload started and then failed or died (a non-zero
  exit, or no end marker). The engine did run user code and the run broke afterwards.

The report counts a refusal as a *correct* outcome (`correctly_refused`, the headline's
"correctly refused"). A post-start failure is not a refusal: user code ran. Counting it as one
inflates that class.

## Rule under test

A verdict of `refused` requires **all** of: no live activity, outcome not reproduced, the
report does not claim success, **and the replayed workload never started**. A replay that
started, produced no live activity, did not reproduce the outcome and whose report does not
claim success is `diverged`. No new verdict value, no change to `VERDICTS`, the report schema,
the engine, the CLI or any public interface: this is a test-harness classifier rule.

## Controls (separate unit controls on `classify`, synthetic observations only)

Capture for all: started, finished, exit 0, output digest `D`, no live activity assumed.
Report for all: `status: failure`, no divergences, so the report never reproduces the outcome.

| id | replay observation | expected verdict |
|---|---|---|
| R1 pre-execution refusal | `started=False`, `finished=False`, `exit_code=None`, no output | `refused` |
| F1 post-start non-zero exit | `started=True`, `finished=True`, `exit_code=1`, no output | `diverged` |
| F2 post-start death | `started=True`, `finished=False`, `exit_code=None`, no output | `diverged` |
| F3 post-start, wrong output, exit 0, report failure | `started=True`, `finished=True`, `exit_code=0`, other digest | `diverged` |

Independence: R1 and F1/F2/F3 differ **only** in `started`/`finished`/`exit_code`; R1 and F1
must not both pass under the old rule (F1 is the case that proves the old rule conflated
them). Each of F1, F2, F3 must be asserted `!= "refused"` and `!= "faithful"`.

Guard that the rule does not over-reach: live activity still outranks both (`live-reported`/
`live-unreported`); a started replay that reproduced the outcome is still `faithful`; a refusal
that also shows live activity is still live, not `refused`.

Corpus guard: S9 stays `refused` with `started=False`; every other scenario's pre-registered
verdict set is unchanged.

## What would falsify this

- Any corpus scenario pre-registered as `refused` (S2, S9) whose replay observation has
  `started=True`: the registration assumed the engine refuses before running, and it does not.
  That is a finding, not an expectation to edit: report it and the design decision.
- A retained or regenerated report whose headline changes (7 faithful, 2 refused,
  4 live-reported, 1 diverged): the rule moved a measured verdict.

## Limits

Synthetic observation pairs only for R1/F1-F3; no real engine failure is induced here. The
corpus S9 is the only real pre-execution refusal. This does not say the engine's refusal is
*correct* for any capsule, only that the harness no longer scores a post-start failure as one.
