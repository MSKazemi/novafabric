---
section: Fixed
---

- **Four more cases where an intervention said a substitution was delivered although the workload never
  saw it now say `substitution_delivered_to_workload: false`, with a `substitution_note`:** a call
  captured without a response (an aiohttp call below the content opt-in) that no replayed call takes a
  reply from; a Bedrock reply that replay cannot serve, such as `replace_model_response` with text of
  another length; an edit of only the `error` block of a failed call whose exception replay rebuilds;
  and an edit of only fields replay does not serve. The delivery flag now follows the answer replay
  builds for the call, so a substitution identical to the recorded reply counts as not delivered too.
