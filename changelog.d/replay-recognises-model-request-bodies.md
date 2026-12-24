---
section: Changed
---

- **`nova replay` also refuses an unrecorded model request on a path it does not know
  (experimental).** A mocked replay judged a `POST` by its path or host only, so a model request to
  another path, such as `/v1/chat` on a local gateway, was sent live, and over loopback the replay ended
  `status: success`, exit 0, with a `diverged` verdict. A `POST` through `httpx`, `aiohttp`,
  `urllib3` or `requests` whose JSON body names a model and holds its input (`messages`, `prompt`,
  `input`, `inputs`, `contents`, `texts`, `query` with `documents`, Cohere v1's `message`, or
  Bedrock's `modelId` with `modelInput`) is now treated like one to a known model path: not sent, and
  the replay fails with `unrecorded_model_call`; `--permissive` sends and counts it. A body with a
  `model` field alone is sent as before. A stream, a file, a form, a compressed body or one over
  16 MiB is not examined and is still sent. **If your own local API takes such a body**, a strict replay
  now refuses the call: add `--permissive`.
