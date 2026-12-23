---
section: Fixed
---

- **An exception class name is no longer redacted as a Mistral key.** The rule for that key knows
  it only by length and alphabet, so a 32-letter name such as `ReplayToolRecordNotServableError`
  in a captured traceback became `[REDACTED:mistral-api-key]`. The rule now leaves a token that is
  letters only, in CamelCase words, ending in `Error`, `Exception` or `Warning`. A random key reads
  like that about 5 times in 10^12. Every other 32-character token is redacted as before. The secret rule pack is now `0.9.1`.
