---
section: Fixed
---

- **The dashboard, the API and the reports show the newer of two eval results recorded at the same
  time.** Two results of an asset can carry the same `run_at`. The promotion gate then used the one
  stored last, but the asset detail, the eval history and the eval regression report could list the
  older one first, or leave the newer one out at the limit, and the release comparison could score
  the older one. An old pass could hide a newer failure. All of them now use the gate's order.
