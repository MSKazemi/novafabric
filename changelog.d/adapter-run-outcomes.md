---
section: Fixed
---

- **OpenAI Agents adapter: a run that raised is no longer recorded as `success`.** A
  `ModelBehaviorError` (a call to an unknown tool, output that does not parse) or your own exception
  inside `with trace(...)` now gives `status: failure`, also when you catch the run's exception inside
  your own trace. A cancelled or abandoned run stays `partial`.
- **Google ADK adapter: a run that did not finish is no longer recorded as `success`.** After `break`,
  an exception in the loop body or `aclose()`, the capsule is `partial` (`partial_reason: abandoned`), or
  `failure` when an agent had reported an error. A run whose task ends before ADK reports the run's end
  (a caught timeout, say) is `partial` too. Stopping at the final answer of an `LlmAgent` tree is still
  `success` when the stream is closed before your task ends; use `contextlib.aclosing` to make sure.
- **Google ADK adapter: a run that ends without an answer is no longer recorded as `success`.** ADK
  can end a run as usual after a model or tool call was cancelled from inside, and it marks an event
  with code still to run, or a hand-over to another agent, as final. These are `partial` now. A
  cancelled `Workflow` function node cannot be seen (see the CLI reference).
- **Behaviour change (Google ADK adapter): a run whose events only write state, or that has no events,
  is now `partial`** (`partial_reason: no_final_response`). It was `success`. Update any check that
  requires `status: success` for such an agent.
- **Google ADK adapter: a cancelled run is closed at once in more cases.** A timeout in your own task now
  writes the capsule and releases the capture hooks before your code goes on, also after a transfer to
  another agent. Which cases still wait for your task to end depends on the `google-adk` release (see the
  CLI reference).
- **Google ADK adapter: ADK's own abort event no longer makes a cancelled run a `failure`.** A run
  stopped with `abort_signal`, or cancelled after a transfer to another agent, is `partial`.
