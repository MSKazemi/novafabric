---
section: Security
---
- **Masking: more credential shapes are replaced** (rule pack 0.15.11, new rules only; support bundle
  and export ruleset `v32`, experimental): npm, PyPI, Databricks, SendGrid, Google OAuth, Vault, age,
  xAI and `sk-None-` keys, Telegram bot tokens
  (in Bot API URLs, or on their own when the secret starts with `AA`), the secret path of Slack, Discord and Teams webhook
  URLs, `Authorization: Basic` credentials and `Cookie` / `Set-Cookie` values, cookies given to
  `curl -b` or held as data (`cookies={…}`, a browser's storage state); the console's record
  panels hide the prefixed keys and webhook URLs too. Capsules written before
  are not changed. Also replaced: a password given to `curl`, `mysql` or `sshpass` (in text, and in the
  recorded command's argument list; a quoted one up to its closing quote), a `.pgpass` line on the usual
  PostgreSQL ports, upper-case `…_PASS`, `…_PWD` and `…SIGNING_KEY` values (a status such as
  `PASSED` or a sentence after such a name stays), `AccountKey=`, Docker
  `auth` entries and npmrc `_auth` lines. What is still not recognised is listed in
  `docs/architecture/run-capsule.md`.
