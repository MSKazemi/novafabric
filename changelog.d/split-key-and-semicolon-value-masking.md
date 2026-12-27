---
section: Security
---

- **More split keys and quoted values are masked.** Capsule rule pack 0.15.7 (39 rules) adds a rule for an `sk-`
  key with an apostrophe inside it. The support bundle and exported records (ruleset `v30`) also mask a short rest of
  letters after such an apostrophe, and a one-word value that follows `;` inside quotes after a token or key name.
  What stays readable is listed in [the Run Capsule page](docs/architecture/run-capsule.md) and
  [the CLI reference](docs/cli-reference.md).
