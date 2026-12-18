---
section: Fixed
---

- **`nova verify` refuses an Evidence Bundle it cannot read with a message, not a traceback.** An
  encrypted entry, a corrupt bzip2 stream, an archive of a newer ZIP version or a member name that
  is not valid UTF-8 ended the command with a Python traceback. It now names the member or says the
  ZIP is not readable, and exits `1`.
- **A manifest can no longer declare the verifier's "unreadable" marker as a file's digest.** Such
  a bundle passed verification with that file unreadable. An unreadable file never matches now.
- **One unreadable bundle no longer turns the server's evidence routes into an error 500.** The
  list shows it as not verified; the detail and verify routes answer 422 with `valid: false`.
