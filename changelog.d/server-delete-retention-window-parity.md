---
section: Security
---

- **Every capsule delete now applies the longest retention window of any registry (experimental).**
  `DELETE /v0/capsules/{run_id}`, `POST /v0/capsules/bulk-delete` and `nova serve`'s
  `DELETE /api/runs/{run_id}` refuse with `retention_window_active` a capsule younger than
  `retention_days` in any registry's `retention-policy.yaml` (an age that cannot be read counts
  as 0, which keeps the capsule), and the refusal names the registry that holds it. Before,
  the server routes applied no window and `nova capsule delete` applied only `--registry`'s,
  so naming another registry avoided it; `--registry` can no longer shorten the window. The
  dashboard route's `force=true` skips this check only; for the `/v0` routes use
  `nova capsule delete --force`.
- **`nova capsule delete --age-days` can only make the retention check stricter (experimental).**
  The check uses the smaller of the typed number and the age from the manifest's `created_at`
  (unreadable counts as 0). Without `--age-days` the age is still 0.
- **Bulk delete and `nova serve`'s delete route finish a delete that was killed midway
  (works today),** after the same checks and under the same lock as
  `DELETE /v0/capsules/{run_id}`. A refused retry or a bulk `dry_run` changes nothing.
