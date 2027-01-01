---
section: Fixed
---

- Dashboard: more of the actions that send something to the server now show the `nova` command that
  does the same, including score submit, incident open, ratchet, saved views, dashboard apply, hold
  release, bundle verify and erasure. The disabled Promote button in the registry no longer names a
  command that does not exist. Commands for saved views, and for knowledge-graph agent queries,
  aliases, the review queue and re-ingest, name the server's folders, or leave a gap for them,
  because their CLI defaults are under the current directory. A server with `NOVA_KG_PATH`,
  `NOVA_KG_ALIAS_DB` or `NOVA_KG_QUEUE_DB` set uses the files those name instead. Placing a hold
  shows no command yet, the "KG Agent Query" panel shows a fixed line without the server's folder,
  and the evidence list's Verify button names `nova verify` only on hover.
