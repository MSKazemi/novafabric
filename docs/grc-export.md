# Verification results for a GRC platform

**Status: experimental.** A Python function writes the result of Evidence Bundle
verification to a JSON or CSV file that you import into, or attach as evidence in, your
GRC or compliance tool. Writing the file uses no network and reads no credential. The
columns are NovaFabric's own: no platform-specific importer is tested, so you map the
columns in your tool. There is no `nova` command for this yet. Sending the file to
[Probo](#upload-to-probo) is a separate function that you call yourself.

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

## Upload to Probo

**Status: experimental. Not run against a Probo server.** The request follows the
source of Probo release `probod/v0.383.2`; Probo's GraphQL schema changes often, so try
it on a test instance first.

```python
import os
from pathlib import Path

from novafabric.interop.grc_probo import upload_to_probo

result = upload_to_probo(
    records,                              # from build_grc_record
    "https://probo.example.org",
    internal_control_id="<id from Probo>",
    token=os.environ["PROBO_TOKEN"],
    allowed_hosts=["probo.example.org"],
    receipt_dir=Path("receipts"),          # must exist
)
print(result.status, result.evidence_id)
```

- It sends one file, the JSON or CSV described above, as evidence of one internal
  control. It takes records, not a path, so it cannot send another file.
- It tells Probo nothing about the control being met. A `failed` result is sent as
  `failed`.
- The host must be in `allowed_hosts`; `http` works for this machine only; redirects and
  proxy environment variables are ignored.
- The request is sent once, because each call creates a new evidence item. After
  `unconfirmed`, look in Probo before you send again. `rejected` means Probo refused
  the request before it ran; any other error reply is `unconfirmed`.
- A receipt is written to `receipt_dir` before and after the send. It holds no token.
  It is a local note, not evidence.
- The file is not signed, and Probo checks no signature. Keep the bundle.
