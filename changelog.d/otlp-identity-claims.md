---
section: Changed
---

- **What OTLP trace ingest does with identity claims.** The user guide now says that the parts of
  one trace sent in several requests stay separate capsules, that span links are neither followed
  nor kept, and that an attribute naming another run does not link to it. New tests cover this for
  JSON and protobuf. No behaviour changed.
