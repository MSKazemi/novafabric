---
section: Security
---
- **Masking: more credential shapes are replaced** (rule pack 0.15.11, new rules only; support bundle
  and export ruleset `v32`, experimental): npm, PyPI, Databricks, SendGrid, Google OAuth, Vault, age,
  xAI and `sk-None-` keys, Telegram bot tokens, the secret path of Slack, Discord and Teams webhook
  URLs, `Authorization: Basic` credentials and `Cookie` / `Set-Cookie` values; the console's record
  panels hide the prefixed keys and webhook URLs too. Capsules written before
  are not changed. Still not recognised without a name beside them: the value after `DB_PASS=`,
  `DB_PWD=`, `SIGNING_KEY=` or `AccountKey=`, `curl -u`, `mysql -p`, a `.pgpass` line, a Docker
  `auths` entry and an npmrc `_auth` line.
