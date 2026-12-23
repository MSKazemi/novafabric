---
section: Added
---

- **`nova diagnose --intervene` can be given the reply the failed call should have returned**
  (experimental). `--reply TEXT` supplies it, `--reply-from RUN_ID[:INDEX]` takes it from a
  successful recorded call, and the result names which (`reply_source`). Without either, a call
  recorded as failed still gets no verdict, and the command now says so.
