---
section: Fixed
---

- **Spool forwarder: a spooled event is deleted only on the acknowledgement of its own publish.**
  Up to v0.113.0 the forwarder took the reply subject from the NATS Go client, and it accepted any
  acknowledgement that named the expected stream and JetStream domain. Each publish now waits on a
  reply subject of its own: the forwarder's inbox followed by 128 bits from a cryptographic
  generator. Only a message on exactly that subject counts. The forwarder subscribes once, to a
  wildcard on its inbox, so the server does not advertise single reply subjects. Delivery is
  unchanged: at least once, the same message IDs (duplicate window), the same stream and domain
  checks, the same 5 s wait, and the same retry when no responder answers
  ([`deploy/hpc/README.md`](deploy/hpc/README.md) §1). Upgrade the forwarder on every node: from
  v0.114.0 on, it no longer accepts an acknowledgement meant for another publish.
