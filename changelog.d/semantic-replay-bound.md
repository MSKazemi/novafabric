---
section: Fixed
---

- **`nova replay --mode semantic` finishes in bounded time.** Its cost grew with the square of the
  number of recorded responses. It now compares at most 50000 pairs (every pair of 316 responses
  with text) for at most 180 seconds, also through `POST /api/runs/{run_id}/replay/semantic`.
  **Behaviour change:** a run past a limit, or with a response over 10000 characters, gets no
  `similarity_score`; the result is `status: failure` (exit 1) and says what was compared.
  `nova session replay` marks such a turn `skipped` and the session `partial` (exit 1), and
  `nova evidence attest-replay` attests `not-compared`. Scores for runs within the limits are
  unchanged.
