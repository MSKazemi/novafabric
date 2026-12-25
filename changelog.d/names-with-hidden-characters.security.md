---
section: Security
---

- **Over HTTP, a new name that shows nothing, or holds a control character, a bidirectional
  embedding, override or isolate, a zero-width space or a byte order mark, is refused**
  (experimental). This holds for SCIM users and groups (400), and for organizations, workspaces,
  membership principals, role subjects and API key owners (422). Other invisible characters, such as
  a soft hyphen or a left-to-right mark, are accepted, and so are the joiners that Persian, Indic
  scripts and emoji are spelled with. `nova server assign-role` and `nova server api-key create` do
  not check for these characters. Names stored before can still be read and removed, and a refused
  name does not keep access that a request takes away.
