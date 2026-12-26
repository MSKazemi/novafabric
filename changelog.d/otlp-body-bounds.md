---
section: Fixed
---

- **OTLP ingest bounds the memory a small-item body can take.** Both OTLP routes now answer 400,
  and write nothing, for a JSON body of more than 1,250,000 objects and arrays, counted before it
  is parsed (experimental). `POST /api/otlp/v1/logs` also refuses a protobuf export of more than
  1,000,000 list items before it is decoded. An export of items that carry values stays under
  both at the 16 MiB body cap.
