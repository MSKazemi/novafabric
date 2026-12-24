---
section: Security
---

- **More URL passwords with an unescaped `/`, `?` or `#` are masked in captured text (works today).**
  Rule `url-password` (pack 0.13.2) now also reads one that starts like a port number
  (`redis://:12345/…@host`), and one in an `http(s)` or `ws(s)` URL when the text after the `@` shows a
  login. References such as `s3://bucket:x/a@b`, `docker://registry:latest/img@v1` and
  `grpc://svc:name/method@v2` stay readable, and so does the placeholder of a port (`$PORT`, `{{port}}`,
  `%(port)s`). The [Run Capsule reference](docs/architecture/run-capsule.md) lists the cases still missed, and
  the URLs without a password that are masked all the same. Capsules already written are unchanged:
  check any that held such a URL, and change the password.
