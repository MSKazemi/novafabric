---
section: Fixed
---

- **A semantic replay that compared nothing no longer reads as a match.** **Behaviour change:**
  when no recorded response has text (tool-call-only turns), `nova replay --mode semantic` gives no
  `similarity_score` (it was `1.0`). `nova session replay --mode semantic` marks a turn with no
  score, including one with fewer than two responses, `skipped` (it was `reproduced`): the session
  is `partial` unless another turn refused or diverged (exit 1), and `notes` says why.
- The re-performance note of a failed semantic replay no longer says the replay completed, and an
  incomplete semantic comparison no longer says a response was compared when it was not.
