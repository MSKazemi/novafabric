---
section: Fixed
---

- **A model call through `nova api-proxy` inside `nova capture` counts once** (experimental): the
  proxy records it, and the capture hooks do not also count it as missing. The count is taken back
  only when the answer proves that the proxy records into the same capsule. Inside a capture the
  proxy's answers carry one extra header, `x-novafabric-proxy-account`.
