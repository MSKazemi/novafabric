---
section: Fixed
---

- **`nova verify` refuses an Evidence Bundle it cannot read with a message, not a traceback.** An
  encrypted entry, a corrupt bzip2 stream, an archive of a newer ZIP version or a member name that
  is not valid UTF-8 ended the command with a Python traceback. It now names the member or says the
  ZIP is not readable, and exits `1`.
