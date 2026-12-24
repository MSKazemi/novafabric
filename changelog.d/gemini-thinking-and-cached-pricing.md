---
section: Fixed
---

- **Gemini thinking tokens count as output, and cached tokens are priced once** (experimental).
  `gen_ai.usage.output_tokens` of a newly captured reply is candidates plus thoughts. An estimate
  charges thinking tokens at the output rate when the catalog has no `reasoning` rate, and takes
  cache reads out of the input charge when it has a `cached` rate. Estimates of existing Gemini
  capsules can change; recorded `nova.cost` amounts do not.
