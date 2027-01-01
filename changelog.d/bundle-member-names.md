---
section: Security
---
- An Evidence Bundle with a member name that is not a plain relative path (an empty, `.` or
  `..` part, or a leading `/`) no longer verifies, in `nova verify` and in the browser verifier.
  Unpacking such a name can write it over another member. NovaFabric does not write these names.
