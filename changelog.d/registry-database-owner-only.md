---
section: Security
---

- **The registry database is closed to other users when it gets a webhook.** The guide said the file
  has mode 0600, but it had the mode the umask gave it, often 0644, while it holds webhook URLs and,
  without a key-encryption key, signing secrets. Creating a webhook or changing its URL now removes
  group and other permissions. For webhooks that exist already, server start warns and
  `nova doctor --check-server` fails until you run `chmod 600` on the database.
  `nova restore` now writes `registry.db` with mode 0600, also from an older backup set; it wrote 0644.
  With `--force`, the database that it moves aside is closed to other users too.
