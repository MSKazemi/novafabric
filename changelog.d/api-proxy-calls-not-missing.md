---
section: Fixed
---

- **A model call through `nova api-proxy` inside `nova capture` is no longer reported as missing
  (experimental).** The proxy recorded the call, and the capture hooks counted it as a missing one in
  a Python client and again in the proxy's own HTTP client. To a host in the URL registry, the
  proxy's request was a second model call. Each call now counts once. The count is taken back only
  when the answer proves that the proxy records into the same capsule, never for another loopback
  address, and a call the proxy could not record, or was killed over, is counted as missing. The proof
  is good for one answer, so one that a gateway sends again proves nothing. A followed redirect is
  judged by its last answer, and a request that `urllib3` or `requests` repeats by every answer it got.
  Should the proxy have to forget more than 10,000 unused proofs, the counted calls read as not known
  (`uncertain_events` in `capture-health.json`, `unknown` in `--coverage`), not as missing.
  Inside a capture the proxy's answers carry one extra header, `x-novafabric-proxy-account`.
- **More than 1,024 capture hand-off files no longer lose counts.** The files past that number were
  removed unread, so 1,500 lost calls read as 1,024. Each now counts as one lost model call.
