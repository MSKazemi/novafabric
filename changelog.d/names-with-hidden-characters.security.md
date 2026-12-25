---
section: Security
---

- **Over HTTP, a new name that shows nothing, is `.` or `..`, or holds a control character, a hidden or
  bidirectional character (a soft hyphen, a word joiner or a tag character, for example), a line or
  paragraph separator, a space other than the ASCII one, a zero-width space or a byte order mark, is
  refused** (experimental). This holds for SCIM users and groups (400), and for organizations, workspaces,
  membership principals, role subjects and API key owners (422). The joiners and direction marks that Persian,
  Arabic, Indic scripts and emoji are spelled with are accepted. `nova server assign-role` and `nova server api-key create` do
  not check for these characters. Names stored before can still be read and removed, and a refused
  name does not keep access that a request takes away.
