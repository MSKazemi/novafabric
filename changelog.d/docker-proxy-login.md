---
section: Security
---
- **Docker runner: a proxy URL that holds a login, `DOCKER_AUTH_CONFIG` and other credentials in
  `DOCKER_*` variables are no longer put on the `docker run` command line**, where other users of the
  host could read them. Each is passed by name, or in a private env file that is removed when
  `docker run` returns. A `DOCKER_AUTH_CONFIG` written over several lines reaches the container as one
  line. For a Docker installed as a snap, which cannot read the host's `/tmp`, the env file is made in
  the home folder.
