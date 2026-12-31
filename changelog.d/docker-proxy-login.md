---
section: Security
---
- **Docker runner: a proxy URL that holds a login is no longer put on the `docker run` command line**,
  where other users of the host could read it. It is passed by name, or in a private env file that is
  removed when `docker run` returns.
