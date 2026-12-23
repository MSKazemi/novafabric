---
section: Fixed
---

- **A 32-letter exception class name in plain text is no longer redacted as a Mistral key.** The
  rule for that key knows it only by length and alphabet, so a name such as
  `ReplayToolRecordNotServableError` in a captured traceback became `[REDACTED:mistral-api-key]`.
  The rule now leaves a token that is letters only, in CamelCase words, ending in `Error`,
  `Exception` or `Warning`. A random key reads like that about 5 times in 10^12. Every other
  32-character token is redacted as before. The secret rule pack is now `0.9.1`.
  Not covered: a 31-letter name written right after an escaped line break or tab, as `\n` or `\t`
  stand in JSON, is still redacted, because the escape's letter counts as the 32nd character.
