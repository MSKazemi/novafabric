---
section: Fixed
---

- **Asset and prompt field diffs report changes they used to miss.** `true` → `1` (or
  `false` → `0`), and an added or removed empty object, were reported as identical by
  `nova asset diff --output-format json`, `nova diff name@v`, `nova prompt diff
  --output-format json` and `GET /api/assets/{name}/diff`; these now report a difference, so
  the CLI commands exit `1` for it where `nova asset diff` and `nova prompt diff` exit `1` on
  any difference. `nova label list` marks a label whose version was unregistered (JSON:
  `registered`). Where `name@latest` (the newest registration) is not the `latest` label's
  version, the CLI says so on stderr and the API adds `latest_note` / `latest_notes`.
- **`nova asset diff` with an unregistered ref now exits `2`, not `1`**, as `nova diff` does, and
  says nothing was compared. `1` means only that the specs differ. A script that tested for `1`
  to catch a missing asset has to test for `2`.
