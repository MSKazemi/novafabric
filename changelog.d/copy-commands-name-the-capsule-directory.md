---
section: Fixed
---

- **Commands shown for copying no longer put a run id where a capsule directory is needed.**
  The dashboard audit log now names the run's directory in commands such as
  `nova export-aibom` and `nova kg ingest`, and the console's export panels show a
  `<capsule_dir>` gap to fill in. `nova scan-secrets` names the directory in its
  `nova redact` hint. A reader without the admin role sees a directory outside the
  home folder by its last part only, so such a command needs the full path added.
