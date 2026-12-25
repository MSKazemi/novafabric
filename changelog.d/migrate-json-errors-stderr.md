---
section: Fixed
---

- **`nova migrate --json-errors` writes only the JSON error to stderr (works today).** A log line came before it when a
  file was refused by the YAML limits, so a script could not parse stderr.
