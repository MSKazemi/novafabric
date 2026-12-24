---
section: Security
---

- **A provider key right after a percent escape is masked in capsules** (works today; rule pack 0.14.1). AWS key IDs,
  GitHub, Slack, Google, GitLab and Stripe keys and JSON Web Tokens were kept when an escape that ends in a letter or a
  digit stood directly before them, as in an encoded URL (`%2FAKIA…`, `%3Dghp_…`) or the text of Python bytes
  (`\x00AKIA…`). Keys known by their shape alone (Cohere, Together, Mistral) are still kept there, because ids and
  digests look the same. Capsules already written are unchanged: check any that recorded such text, and change the key.
