---
section: Security
---

- **Errors from the export and evidence routes of `nova serve` no longer repeat internal text.** A
  refused export (403, 409, 422), an evidence bundle that cannot be read (413, 422), an unusable signer
  trust list (500), a refused request path (400, 403) and a missing optional module (501) answer with
  the same status, a short fixed message, the run id where there is one, and an error reference. The
  detail, such as a policy's reason or the files in the way, is in the server log.
