---
section: Added
---

- **You are told when text you store in the registry looks like it holds a credential.** `nova register`
  keeps a spec as you wrote it, since its digest covers your text, so a key pasted into a description
  used to be stored without a word. It now prints a warning on stderr that names the field and the kind of
  key, never the value. The exit code does not change. The same warning covers `nova suggest-register`,
  `nova prompt register`, hold reasons, approval notes, annotation notes and queue descriptions, and the
  rationale of `nova redact --mark-unsafe-skip`. The dashboard's register and approve routes return it in an
  optional `warnings` list, and the Python functions log it. Only known key formats are found.
  At most 65,536 characters of one record are checked, so a long text cannot hold up the server; the
  warning then says that the text was not checked in full.
