---
section: Fixed
---
- The console's trace waterfall places bars by the recorded start times only. Offsets now count from
  the start of the run instead of from the first model or tool call, spans that started together stay
  together, and a span with no recorded start is listed with no bar instead of after its sibling.
- The agent swimlane marks a call with no recorded start time with a dashed bar and says that its
  place at the left edge is not a time.
