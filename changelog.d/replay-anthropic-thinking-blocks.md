---
section: Added
---

- **Opt-in: replay serves back Anthropic `thinking` and other reply blocks** (experimental). By
  default nothing changes: a capsule keeps only the type and count of reply blocks other than
  `text` and `tool_use`, and a replayed reply comes without them, with a warning. With
  `NOVAFABRIC_CAPTURE_REPLY_BLOCKS=1` at capture, those blocks are stored, including the model's
  thinking text and signatures, under the same redaction and content rules as other response
  text, and replay serves them. A block that redaction or masking rewrote is left out with a
  warning; this includes much `redacted_thinking` data, which redaction rules match by chance. The
  setting covers replies only: a block your code sends back in a later request is recorded with
  that request, as before. Capsules recorded earlier replay as before.
