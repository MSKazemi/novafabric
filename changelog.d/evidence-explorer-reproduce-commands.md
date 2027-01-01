---
section: Fixed
---

- **Evidence Explorer example: the reproduce commands now show the tamper failure they describe.**
  The commands in `examples/hf-static-space` and on the page did not turn payload capture on, so the
  tool records held no result, the one-value edit changed nothing and `nova verify` exited 0. They now
  set `NOVA_CAPTURE_LEVEL=forensic`, as the example's builder already did. The page is not published
  anywhere.
