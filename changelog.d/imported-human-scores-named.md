---
section: Fixed
---

- **A human score imported from Langfuse or MLflow no longer counts as a recorded human review.** The
  promotion dossier shows it with `"imported": true`; if there is no other review, the status is
  `imported` and human review stays in `not_assessed`. `nova eval inter-rater` and
  `nova eval suite-chain verify` say how many human scores were imported, and
  `nova eval score list` marks them. The verdicts and exit codes of these commands are unchanged.
