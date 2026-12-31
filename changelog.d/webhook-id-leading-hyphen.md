---
section: Fixed
---
- A new webhook id no longer starts with `-`, which `nova server webhook deliveries` read as an option. An id from an earlier release that starts with `-` or `_` can now be read there: the command refused it before. Put one that starts with `-` last, after `--`.
