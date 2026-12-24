---
section: Fixed
---
- **A path the system refuses is one `error:` line with exit 2 in every command** (works today). No
  permission, a symbolic link loop, a name that is too long or a file where a directory is needed
  gave a traceback in `nova init`, `capture`, `serve`, `server start`, `doctor`, `events tail`,
  `support-bundle` and others when the command had no check of its own. A URL given as a path is
  not repeated in that line, because it may hold a password.
