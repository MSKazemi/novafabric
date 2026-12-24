---
section: Security
---

- **Support bundles, `nova serve` logs and SIEM exports read a percent-encoded parameter name**
  (works today). A value after `?pass%77ord=` or `&%74oken=` was written to support bundles, `nova
  serve` log lines and SIEM exports unchanged. So was the value of a nested parameter such as
  `?user[password]=` or `?user%5Bpassword%5D=`. Check bundles and exports made by an earlier release
  before you pass them on.
