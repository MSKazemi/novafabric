---
section: Security
---
- **Masking: current LangSmith keys (`lsv2_pt_`, `lsv2_sk_`, `lsv2_tr_`) and GitHub App installation
  tokens written as `ghs_<app id>_<JSON Web Token>` are now replaced** (rule pack 0.15.11, two new
  rules; support bundle and export ruleset `v32`, experimental). Capsules written before are not
  changed: search them for `lsv2_` and `ghs_` and revoke what you find. A consumer that matches
  `redaction_ruleset` accepts `adr0187-v32`. The console's record panels do not print
  an `lsv2_` key either.
