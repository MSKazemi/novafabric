---
section: Fixed
---
- `nova eval contamination-check --registry` now refuses a registry with a misspelled list name, such as `superceded`, when the list it misspells is absent, instead of ignoring it and reporting its datasets as current. Other keys, such as `superseded_at`, are still accepted as metadata.
