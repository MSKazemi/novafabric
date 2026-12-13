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

## Amendment, 2026-12-12 — a registered falsifier fired (S2); owner chose a distinct verdict

Written after running the strict rule once against the corpus and **before** the code below
exists. The measurement that triggered it: with the strict rule, `S2` (record.tool at the
standard capture level, registered `refused`) scored `diverged`. Its replay observation, from
the harness-owned marker file: `started=True`, `finished=False`, `exit_code=None`, no output,
no live activity. The engine's own report: `status: failure`, `exit_code: 1`,
`model_calls_mocked: 2` of `model_calls_recorded: 2`, divergence `tool_result_not_servable`.
So S2 is a **mid-run engine refusal**: the workload started, both recorded model calls were
served, then the engine refused the unservable tool call. It is not a pre-execution refusal;
only S9 is. The earlier headline "2 correctly refused" therefore counted one of each.

The original rule is not edited above. Owner decision (asked 2026-12-12, answer "add a
distinct verdict"): the harness gets a seventh verdict, `refused-mid-run`.

### Amended rule (test-harness classifier; engine, schema, CLI and interfaces untouched)

No live activity, outcome not reproduced and the report does not claim success, then:

| replay | the report names a refusal (a divergence kind containing `not_servable`) | verdict |
|---|---|---|
| never started | either | `refused` |
| started | yes | `refused-mid-run` |
| started | no | `diverged` |

### Added controls

| id | replay observation | report | expected |
|---|---|---|---|
| M1 | started, not finished, no exit code, no output | failure + `tool_result_not_servable` | `refused-mid-run` |
| M2 | M1 but the report claims success | success + `tool_result_not_servable` | `diverged` |
| M3 | never started | failure + `tool_result_not_servable` | `refused` |
| M4 | F1 (non-zero exit, finished) | failure, no refusal divergence | `diverged` |

Corpus: `S2` is registered `{refused-mid-run}`; `S9` stays `{live-reported, refused}` and must
still be `refused` with `started=False`. The per-surface report gains a `refused_mid_run`
count and headline class beside `correctly_refused`, so a mid-run refusal is not counted as a
pre-execution one. Evidence generated before this amendment records S2 as `refused`; it is left
unchanged and is not re-scored. A report regenerated from a fresh session must show the headline
split `1 correctly refused` + `1 refused mid-run`, otherwise this amendment is wrong.

### Falsifiers added

- A fresh session whose S2 is not `refused-mid-run`, or S9 not `refused`.
- Any scenario other than S2 changing verdict class against its registration.
- A mid-run refusal verdict for a replay whose report claims success, or whose divergences name
  no refusal.

## Amendment, 2026-12-13 — the mid-run rule matches one divergence kind exactly

Found in review, before this slice was merged; the amendment above is not edited except for
the count of verdicts ("sixth" was wrong, `refused-mid-run` is the seventh). Its rule accepted
any divergence kind *containing* `not_servable`. That is too wide: under `--permissive` the
engine adds `model_surface_not_servable` as a **warning** and keeps running the workload, so a
later crash for any other reason was scored `refused-mid-run`, a refusal that never happened.

The rule now reads: "the report names a refusal" means a divergence kind equal to
`tool_result_not_servable`, the mid-run refusal the engine raises for an unservable tool call.
Another mid-run refusal kind, if the engine gains one, is added here by name first.

| id | replay observation | report | expected |
|---|---|---|---|
| M5 | F1 (started, finished, exit 1) | failure + `model_surface_not_servable` | `diverged` |

M5 was run against the old rule first and returned `refused-mid-run`. No corpus scenario or
other control takes this path, so no registered verdict set changes (S2 and S9 included).
