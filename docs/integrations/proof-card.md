# Offline evidence proof card

**Status: experimental.** Python API only; there is no `nova` command for it.

A proof card is a short Markdown summary of one offline verification of a Run Capsule, to put next
to a run in a tracker. It tells a reader what was checked, what was not, and how to check it again.

```python
from novafabric.interop.proof_card import build_proof_card, render_markdown

card = build_proof_card("path/to/capsule")          # ca_bundle=, tsa_ca_bundle= are optional
text = render_markdown(card)
```

Building a card needs no server, network or database. It runs the same verification as
[`nova verify`](../cli-reference.md#nova-verify-capsule), including this host's `novaseal.yaml` when there is one.

To store it on an MLflow run, log the text as an artifact with your own MLflow client. NovaFabric
does not do this for you, and MLflow verifies nothing:

```python
from mlflow.tracking import MlflowClient

MlflowClient("http://127.0.0.1:5000").log_text("<mlflow-run-id>", text, "novafabric-proof-card.md")
```

MLflow only keeps the text. The command on the card needs your copy of the capsule and no server, so it
works after the MLflow server is gone, on a machine without the signing key.

## What the verdict means

| `verdict` | Meaning |
|---|---|
| `verified` | `nova verify` would pass on these files. It does not mean the signer or the time is established. |
| `failed` | A seal is present and fails, was removed without explanation, or the capture did not finish. |
| `unverified` | No seal, or verification could not be run. |

Each check is `passed`, `failed` or `unverified`. With a self-asserted key, "Signer identity" is
`unverified` and the headline says so. Without a TSA anchor, "Timestamp" is `unverified`. A
"Transparency log" check that rests only on the proof carried in the capsule is `unverified`.

## What is on the card

The verdict and checks in fixed wording, the run id, the capture origin recorded in the manifest,
the capsule digest (the one the [MLflow back-link](mlflow.md) tags a run with), the time of the
check, the limits and the verify command.

Not copied: paths, file names, capsule content, the command line, host names, certificate subjects
and error messages. A run id that is not letters, digits, `_` or `-` (at most 128) is left out. A
run id of that form is copied as it is, so do not put private information in one. A failed card
carries no digest. The command shows `<capsule-directory>`, `<ca-bundle>` and `<tsa-ca-bundle>` as
placeholders.

## Limits

- The card is unsigned text. Anyone who can edit it can change it. Run the command on your own copy
  of the capsule.
- A seal does not show that every event was recorded, or that the recorded content is true.
- The card does not check the tracking server, its run or its tags.
- It is not a link: the reader needs the capsule from you, and the CA bundle if one was used.
