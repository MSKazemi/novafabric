---
section: Fixed
---

- **The support bundle and exported records mask two more forms of a secret** (ruleset `v28`): a
  value in quotes that starts with `;` under a password name, also without a digit (a value that
  holds brackets, `=`, `+` or a backslash is not covered), and the rest of an `sk-` key that an
  apostrophe splits, also when that rest is short and holds a digit or starts with `-` or `_`.
