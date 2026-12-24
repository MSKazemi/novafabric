---
section: Added
---

- **A run can pin the skill file it loads and say whether the registry agrees** (experimental, first
  ships in 0.125.0). Register the skill's text as a prompt asset, then call
  `record.skill("prompt:inspect@production", "SKILL.md")` under `nova capture`. `assets.jsonl` gets the
  version and content hash, the file's digest and a status: `match`, `changed`, `missing`, `revoked`
  (archived), `unreadable` or `unknown`. Registry assets are not signed, and the record says so.
