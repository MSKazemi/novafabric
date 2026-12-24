# Re-registration of S16 to S20: a tool the capsule holds no result for

The registered texts of these scenarios are unchanged; this file replaces one expected result
in them, the verdict. **It was written after the new verdicts of S16 to S19 had been seen**, so
it records a changed rule and is not a prediction for them. S20 was not measured when this was
written (the `ollama` SDK was not installed): for it, this is a prediction.

## What changed

A mocked replay in which a served model reply asks for a tool the capsule holds no result for is
no longer `faithful` when that tool ran live or may have. The report names it in
`replay_contract.tool_calls_undeclared`, and the verdict is `not_compared`. Before, the same
replay read `faithful` with no live call counted.

## Expected results

| Scenario | What the workload does with the tool call | Outcome listed | Verdict before | Verdict now |
|---|---|---|---|---|
| S16 | computes the result itself (`double`) and sends it back | `ran_live` | `faithful` | `not-compared` |
| S17, S18, S19, S20 | reads the call (`get_weather`) and never answers it | `not_known` | `faithful` | `not-compared` |

Every other registered result stands: the recorded output is reproduced, both model calls are
served, no request reaches the server, and the controls keep their verdicts.

For S17 to S20 the workload is known to run no tool, and the engine cannot know it: a workload
that runs the tool and sends nothing back looks the same. The verdict is therefore stricter than
the truth there, and that is the price of the rule.

The stream-chunk cases of `PREREGISTRATION-stream-followups.md`, part A, keep `faithful`. Their
agent now forces its one tool (`tool_choice`), which is how a workload says that the arguments
are its output.

## What would falsify this

Any of S16 to S20 reading `faithful`; one of them reading `not-compared` with another check than
`undeclared_tool_calls` and `live_calls` undecided; or a changed output, request count or
control verdict.
