---
section: Security
---

- **A credential parameter in a recorded URL is masked in more spellings (works today).** The value of `auth=`,
  of a name with an index (`key[]=`), with percent-encoded letters (`k%65y=`) and after a `;`
  (`?a=1;key=…`) is recorded as `[REDACTED:url-credential]`, in request URLs and in other captured text such
  as an error message. Capsules recorded before are not changed; `docs/faq.md` lists the names.
