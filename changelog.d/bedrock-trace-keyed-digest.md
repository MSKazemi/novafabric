---
section: Security
---

- **A Bedrock AgentCore trace that is not kept leaves a keyed digest** (experimental). Below the
  `forensic` capture level, `bedrock-traces.jsonl` held a plain SHA-256 of the trace body. It now
  holds an HMAC under this installation's content-digest key, taken after secrets are masked, with
  the key's id in `digest_key_id`. When the key cannot be used, or the trace is over 64 KiB, there is
  no digest and `digest_omitted` says why. Earlier records stay readable; their digests are not
  comparable with new ones.
