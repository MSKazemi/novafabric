# Verification results for a GRC platform

**Status: experimental.** A Python function writes the result of Evidence Bundle
verification to a JSON or CSV file that you import into, or attach as evidence in, your
GRC or compliance tool. NovaFabric uploads nothing, uses no network and reads no
credential. The columns are NovaFabric's own: no platform-specific importer is shipped
or tested, so you map the columns in your tool. There is no `nova` command for this yet.

```python
from pathlib import Path

from novafabric.evidence.bundle_verify import load_trusted_public_keys
from novafabric.interop.grc_export import build_grc_record, write_grc_export

trusted = load_trusted_public_keys(Path("trusted-signers.pem"))
records = [
    build_grc_record(p, trusted_public_pems=trusted, control_ids=["CTL-1"])
    for p in sorted(Path("bundles").glob("*.zip"))
]
write_grc_export(records, Path("verification.csv"), "csv")  # or .json, "json"
```

The verifier is the one behind `nova verify <bundle>.zip`. The output file must not
exist yet.

## Status values

| `status` | Meaning |
|---|---|
| `passed` | Every check passed, every member is signed, and the signer is one of the keys you gave. |
| `inconclusive` | The bundle is consistent, but you gave no trusted key, or it is an older bundle with unsigned members. |
| `failed` | At least one check failed, including a signer that is not in your keys. |
| `error` | The file could not be read or is not a verifiable bundle. |

Map only `passed` to a passing control test.

## What the record does not say

- `declared_control_ids` are the ids you passed in. NovaFabric does not assess them, and
  a `passed` bundle is not evidence that a control is met.
- `not_checked` lists checks outside this export: the local seal, key revocation and,
  when the bundle carries one, the RFC 3161 timestamp (use `nova verify --tsa-ca-bundle`).
- `bundle_id` and `created_at` are filled only when a signature covers them. `run_ids`
  come from signed run statements.
- The export file itself is not signed. Keep the bundle: `bundle_sha256` identifies it.

The record holds no prompts, responses, environment values or local directory paths.
Problem lines name files inside the bundle.
