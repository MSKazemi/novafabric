---
section: Fixed
---

- **Inline media in a recorded Bedrock Converse request is stored as a reference.** The `image`, `document`,
  `video` and `audio` blocks of a Converse request, also inside `toolResult.content`, and `guardContent.image`,
  kept their base64 bytes in `model-calls.jsonl`. They are now recorded like other providers' media: type, size
  and SHA-256, with the bytes under `outputs/` only with `--capture-media`. Replay and `nova diff` compare them
  by content, so existing capsules still match; those capsules are not rewritten and keep the bytes. Media in
  a Converse response is not covered.
