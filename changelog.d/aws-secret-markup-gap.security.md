---
section: Security
---

- **An AWS secret access key is masked next to its key name in XML, Markdown and `=>` pairs**
  (works today; rule `aws-secret-access-key`, pack 0.12.5). The value stayed in clear in
  `<SecretAccessKey>…`, in a Markdown table, code span or bold name, after `=>`, and in a JSON line
  that writes `>`, `=` or a quote as `\u003e`, `\u003d`, `\u0022` or `\u0027`. A binary file that
  holds the name and the value on two lines is now dropped from the capsule, as one that holds them
  on one line already was. Capsules already written are unchanged: if a captured workload printed
  the key in one of these forms, check its capsules before you share them, and rotate the key.
