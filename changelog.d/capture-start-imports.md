---
section: Changed
---

- **`nova capture` starts and finishes with about 0.6 s less CPU time.** The process of `nova capture`
  loaded the signing, export and replay engines and an HTTP client on every run, and wrote `env.lock`
  with the slower of two emitters that give the same bytes. It now loads them only for a run that
  seals or sends a webhook. Measured on one busy 12-thread laptop, the process went from 1.90 s to
  1.31 s of CPU time for an unsealed run (median of 5). A sealed run still loads the signing engine.
  The capsule is the same, and the hooks still import every installed SDK at the start unless you
  pass `--fast-emit`.
