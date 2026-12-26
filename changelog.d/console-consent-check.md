---
section: Added
---

- **The Evidence tab can check the consent receipts of a run (experimental).** On a server started with
  `nova serve --experimental --console-read`, **Verify receipts** shows how many receipts are intact and
  names each one that is not, as `nova consent verify` does. It says nothing about whether a consent was
  valid. The commands that change consent records are shown to copy and are not run by the console.
