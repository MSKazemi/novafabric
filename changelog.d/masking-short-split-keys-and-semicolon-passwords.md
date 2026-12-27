---
section: Fixed
---

- **The support bundle and exported records mask two more forms of a secret** (ruleset `v28`): a
  password in quotes that starts with `;`, also without a digit, and the rest of an `sk-` key that an
  apostrophe splits, also when that rest is short and holds a digit or starts with `-` or `_`.
