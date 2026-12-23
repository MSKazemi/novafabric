---
section: Fixed
---

- **The collector spool no longer accepts an event the forwarder cannot publish.** An event just
  under 1 MiB was spooled, refused by NATS once headers were added, and stopped forwarding for
  good. The writers (`Spool.Write`, `SpoolWrite`, `NovaPySpool`) now refuse an event over
  1 MiB less 4 KiB. Segments already spooled are not changed.
- **`SpoolWrite` returns `-1` for a negative event length** instead of crashing the process that
  loaded the library.
- **The batch signer logs only the first 64 bytes of a rejected `envelope_version`**, which the
  sender controls and could fill with record content.
