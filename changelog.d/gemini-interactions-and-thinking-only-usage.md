---
section: Fixed
---

- **Gemini Interactions API calls, and Gemini replies that only thought, carry their token usage**
  (experimental). An Interactions API reply, streamed or not, was recorded with 0 tokens; its model
  and its input, output, cached, thinking and tool-use counts are now read. An interaction that is
  still running, or whose stream was cut, gets no counts. Reading one back with `GET` records no
  counts, so that an earlier call is not counted twice; the tokens of a background interaction,
  which are only reported that way, are therefore not recorded. A Gemini reply that spent its
  whole output on thinking has no
  `candidatesTokenCount`: `gen_ai.usage.output_tokens` was 0 and is now the thinking count when the
  reply's total confirms it, and `nova cost estimate` charges it once. A count the reply did not send
  stays absent from `nova.usage`. Existing capsules are unchanged.
