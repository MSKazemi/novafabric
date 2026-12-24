---
section: Security
---

- **More refusals name no server path (works today).** When a capsule's folder or `capsule.yaml`
  could not be read, the 409 of `nova server` for that capsule carried the operating system's text,
  which can hold the full path of the folder. `POST /api/kg/ingest-all` answered a missing capsule
  directory with its full path. Both now answer a fixed text; the first has an error reference, and
  the server log has the cause. An unexpected error while a query, a widget or a new incident is
  processed is answered the same way. Status codes are unchanged. A disk error of the server while
  it reads a bzip2 member of an upload is no longer reported as a corrupt archive.
