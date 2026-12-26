---
section: Added
---

- **The dashboard's Eval tab shows a run's scores, eval cards and score definitions** (experimental; needs
  `nova serve --experimental --console-read`). It says what was not checked: without a public key no card
  signature is checked, and rater agreement, contamination, suite chain, dataset version and the gate are
  listed with their commands. The other `nova eval` commands stay copy only, each with its reason.
