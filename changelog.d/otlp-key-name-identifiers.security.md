---
section: Security
---

- **OTLP ingest masks more identifiers in an attribute name** (experimental). A UUID and a run of
  16 or more hex digits that holds both a digit and a letter are now written as `[REDACTED:uuid]`
  and `[REDACTED:hex]`, by trace and by log ingest, and log ingest now masks an e-mail address
  there too. A name with one of these is searched for secrets before it is masked. A token of no
  known form in a name still stays. Records already written are not
  changed.
