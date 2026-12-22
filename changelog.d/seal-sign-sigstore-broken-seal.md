---
section: Fixed
---

- **`nova seal sign --backend sigstore` refuses a capsule whose seal fails.** A manifest
  file inside a capsule edited after sealing was signed and logged publicly. The command
  now exits `2`, signs nothing and contacts no one, as the dashboard's sign route does.
