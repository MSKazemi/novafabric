---
section: Security
---

- **Support bundles, `nova serve` records and SIEM exports mask more secret forms** (ruleset `v22`,
  experimental): a value in a header or flag right after a line break written as `\n`, a `Bearer`
  credential or an `sk-` key that holds an apostrophe, a quoted value that starts with `;` or `,`,
  and `clientAssertion`. A value with a space and no quotes, and a value written right after its
  name with nothing between them, are still not fully masked. Make a support bundle again before
  you share an older one.
