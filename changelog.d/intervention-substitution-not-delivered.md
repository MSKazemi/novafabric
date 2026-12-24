---
section: Fixed
---

- **An intervention no longer reports a substitution as delivered when replay answered the call as
  recorded.** A call made outside the model SDKs (httpx, requests, aiohttp) is served its recorded
  response bytes, and a failed call raises its recorded error, whatever reply was substituted. Both
  said `substitution_delivered_to_workload: true`, so `nova diagnose --intervene` could report
  `REFUTED` for a hypothesis it never tested. The result now says `false` with a `substitution_note`,
  and the verdict is `INCONCLUSIVE`. A `REFUTED` recorded earlier on such a call is worth running
  again.
