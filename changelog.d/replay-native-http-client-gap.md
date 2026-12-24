---
section: Fixed
---

- **A replay no longer reports complete network coverage when a native HTTP client was loaded
  (experimental).** `curl_cffi`, `primp`, `pycurl`, `pyreqwest`, `rnet` and the AWS CRT HTTP
  client (`smithy_http.aio.crt`) open their connections outside Python, so a model request
  made through one was not counted while `network_observation_coverage` read `complete`. A
  process that loads one is now named in `network_observation_gaps` and the coverage is
  `partial`; the fidelity verdict is then not `faithful`, and `nova replay --require-faithful`
  exits 4 for such a run. The list is closed: other native code
  can still connect unseen.
