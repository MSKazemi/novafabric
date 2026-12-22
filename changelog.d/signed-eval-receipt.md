---
section: Added
---

- **A Hugging Face evaluation receipt can be saved signed (experimental, Python API only).**
  `write_signed_eval_receipt` writes it as a DSSE envelope signed with your ed25519 key, and
  `read_signed_eval_receipt` returns it offline only if the signature verifies. With `item_capsules=True`, the receipt references each item's Run Capsule,
  Building any receipt now refuses an
  experiment that no longer matches its `content_hash`. See
  [Hugging Face](docs/integrations/huggingface.md).
