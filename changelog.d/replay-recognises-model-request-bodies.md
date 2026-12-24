---
section: Changed
---

- **`nova replay` also refuses an unrecorded model request on a path it does not know
  (experimental).** A `POST` whose JSON body names a model and holds its input is now treated like
  one to a known model path: not sent, and the replay fails with `unrecorded_model_call`. A body
  with a `model` field alone is sent as before, and a stream, a file, a form, a compressed body or
  one over 16 MiB is not examined. **If your own local API takes such a body**, add `--permissive`.
