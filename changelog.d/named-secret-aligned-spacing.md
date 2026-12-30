---
section: Fixed
---

- A secret after a name such as `password:` or `api_key =` is now masked when its columns are aligned
  with up to 64 spaces or tabs, also under a quoted JSON key. Before, more than 4 left the
  value in the capsule. Rule pack 0.15.10. If a config, a log or an output of an earlier run aligns
  such columns, check that capsule and rotate the value. A replay cannot reproduce the argument
  digests of an earlier pack and says so.
