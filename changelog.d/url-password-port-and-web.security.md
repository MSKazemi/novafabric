---
section: Security
---

- **More URL passwords with an unescaped `/`, `?` or `#` are masked in captured text (works today).**
  Rule `url-password` (pack 0.13.2) now also reads one that starts like a port number
  (`redis://:12345/…@host`), and one in an `http(s)` or `ws(s)` URL when the text after the `@` shows a
  login. References such as `s3://bucket:x/a@b`, `docker://registry:latest/img@v1` and
  `grpc://svc:name/method@v2` stay readable. The cases still missed are listed in the
  [Run Capsule reference](docs/architecture/run-capsule.md). Capsules already written are unchanged:
  check any that held such a URL, and change the password.
