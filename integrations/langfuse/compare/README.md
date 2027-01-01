# Langfuse, NovaFabric, or both

**Status: planned. Nothing has been run, and there is no result.** Only the scoring and the
losing rules exist, in [`comparison_rules.py`](comparison_rules.py), written before any run so
that a result cannot shape them. The workload, the store readers and the run are not written.

The idea: one small agent program, with a stand-in model on the same machine, goes wrong in
known ways. Each store is then asked the same questions, and every answer is compared with what
the program itself wrote down: correct, wrong, or no answer. A wrong answer is worse than none.

| Arm | What it is |
|---|---|
| `langfuse` | self-hosted Langfuse and its Python SDK, set up as its documentation says |
| `langfuse+code` | the same, plus what an author would add: digests, a prompt link, a signed export |
| `novafabric` | `nova capture` with a seal, at the default level |
| `both` | the program with the Langfuse SDK, run under `nova capture` |

`imported`, the Langfuse spans imported into a capsule, is a control and not a contender.

## Rules

- A question is lost by the store with more wrong answers; if those are equal, by the one with
  fewer correct ones.
- NovaFabric loses as a whole if `langfuse+code` is at least as good in questions 1 to 6, 9 and
  10 and costs less. Which cost decides is still open and has to be fixed before a run.
- "Use both" is allowed only if `both` has more correct answers than each alone, and no more
  wrong ones than the better of the two.
- An answer counts only if every round gives it.
- No single total is given as a headline.
- A run is void if a control does not fail: an empty store scores, exchanged truths still
  score, an import is reported as seen or answers more than Langfuse, a fake receiver is
  accepted, or an untouched store is called altered.

A second run by the same authors is not an independent repeat.
