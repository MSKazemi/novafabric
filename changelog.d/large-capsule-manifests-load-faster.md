---
section: Fixed
---

- **A large capsule manifest is read much faster.** YAML over 64 KiB is now parsed with
  libyaml when it is printable ASCII and uses nothing that libyaml could read differently
  from PyYAML (no anchors, aliases, tags or block scalars, for example). The same limits and
  value rules apply, and every other document, and every one that is refused, is read as
  before. A host with no NovaSeal log also no longer parses the manifest of an unsealed
  capsule a second time to look for a removed seal.
