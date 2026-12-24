---
section: Security
---

- **An AWS secret access key is masked after any mix of gap characters next to its key name**
  (works today; rule `aws-secret-access-key`, pack 0.12.4). Before, the value stayed in clear after
  some of them, such as a shell default (`${AWS_SECRET_ACCESS_KEY:-…}`), a CSV pair
  (`aws_secret_access_key,…`) or `=,`, and in a JSON line after a line break or a tab. Whitespace, quotes, a backslash and `: = , -` now count in any
  order. Capsules already written are unchanged: if a captured workload printed the key in one of
  these forms, check its capsules before you share them, and rotate the key.
