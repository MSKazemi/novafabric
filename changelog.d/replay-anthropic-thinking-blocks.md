---
section: Fixed
---

- **Replay serves back Anthropic `thinking` and other reply blocks** (experimental). Before, a
  capsule kept only the type and count of blocks other than `text` and `tool_use`, so a replayed
  reply was incomplete. The capsule now stores those blocks, including the model's thinking text,
  under the same redaction and content rules as other response text. A block that redaction or
  masking rewrote is left out of the replayed reply with a warning; this includes many long
  signatures, which redaction rules match by chance. Capsules recorded earlier replay as before.
