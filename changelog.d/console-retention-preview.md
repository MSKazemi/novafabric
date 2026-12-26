---
section: Added
---

- **The Storage tab previews retention for a registry (experimental).** On a server started with
  `nova serve --experimental --console-read`, it shows what `nova retention status`, `plan` and `explain`
  print: what is due, what is held back and why. It removes nothing; `nova retention apply` stays a command.
