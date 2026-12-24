---
section: Security
---

- **A Merkle log location written as `user:password@host` without a scheme is refused** (works
  today). It was opened as a file, which created a file named with the password. Write
  `postgresql://user:password@host/dbname`. A file that really has such a name is written
  `./name` or as an absolute path. An existing file under exactly the configured name can still be
  read and verified, but no entry is appended to it: prefix `./` to keep sealing into it. `nova`
  now ends a refused log location with one `error:` line and exit code 2.
