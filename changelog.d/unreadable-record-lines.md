---
section: Fixed
---

- **A capsule with unreadable call records is no longer reported as empty or fully replayable.** A line of
  `model-calls.jsonl` or `tool-calls.jsonl` that is not a JSON record was left out silently, so a stream of only such
  lines gave `nothing_recorded: true` and `replayable: full`. It is now `partial` with the new reason
  `record_not_readable` (experimental), in `nova capture`, `--require-replayable` and
  `GET /api/runs/{run_id}/replayability`, and so is a `capture-health.json` that
  cannot be read or whose drop count for one of the two files is not a count. `nova replay --dry-run`
  names the lines instead of saying "No tool calls in this capsule", and no longer fails on a line that is JSON but not
  an object.
- **A capsule that lost a tool call is no longer reported as empty or fully replayable.** `replayability.json` counted
  only the model calls of `capture-health.json`. Dropped or uncertain tool calls now give `partial` with the new reason
  `tool_call_not_recorded` (experimental), and `--require-replayable` exits `4`.
- **The dashboard's replayability report counts the calls capture dropped.** The server left out
  `capture-health.json`, so it could say `full` where the capsule's own report said `partial`. For an empty recording the
  report now says that nothing was recorded, not that every call is served.
