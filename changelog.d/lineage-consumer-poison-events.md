---
section: Fixed
---

- **One lineage event the store cannot write no longer holds every other message in its batch.** A `run_id`,
  `artifact_id` or `event_id` holding a lone surrogate (`"\ud800"`) passes JSON parsing but cannot be encoded as
  UTF-8, so the whole flush failed, nothing was acknowledged, and the batch was redelivered for ever. Such an event is
  now refused as malformed. When a flush fails, each message is written alone, and the ones that write are
  acknowledged. A message whose rows cannot be built from its event is acknowledged without its edges and counted
  (`poison_messages`, logged as an error). After any other failure the message stays unacknowledged and is
  redelivered.
  A message nested too deeply to parse is acknowledged and skipped as malformed; it used to stop the consumer.
