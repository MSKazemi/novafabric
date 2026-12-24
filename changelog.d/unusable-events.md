---
section: Fixed
---

- **One event over the destination's size limit no longer stops the spool forwarder.** When the NATS
  server (`max_payload`) or the stream (`max_msg_size`) refuses an event for its size,
  `novafabric-spool-forwarder` (experimental) keeps it as `refused-<digest>.unreadable` in the spool
  directory, logs a warning and sends the events behind it; `--drain-until-empty` then exits `3`.
  Before, it exited `1` at that event on every restart.
- **The forwarder takes the run from `run_id` only.** A field such as `RUN_ID` could choose the
  subject an event was published on. Such an event now goes to `<prefix>.unknown`.
- **`started_at` must be a time.** `EventEnvelope`, `from_cloudevents` and `validate_event` accepted
  any text unless an optional package was installed. They now
  refuse one that is not an RFC 3339 time with a zone, as the schema already said.
- **`nova kg ingest --source nats` says what it did not use.** `Ingested N` no longer counts events
  that added no edge; they, and messages that are not a JSON object, have lines of their own. An
  event whose agent, model, tool or endpoint name has no UTF-8 form is skipped with a warning; it
  made every write fail, so its batch was redelivered without end. An event with a null `agent_id`
  is skipped instead of being filed under an agent named `none`.
- **Two different events under one `event_id` are reported.** `nova collector rebuild` keeps both and
  lists the id in a warning and in the report's new `conflicting_event_ids`. The lineage consumer
  still skips the second one, now with a warning and a `conflicting_duplicates` count.
- **The evidence consumers name the event they cannot use.** Their warnings give its `event_id` and
  `run_id`, and `NATSJetStreamConsumer.dead_letter` returns the dead-letter list.
- **A record that arrives after its capsule was finished is logged**, once per stream; it was dropped
  without a word. The warning for a lost capture record no longer says that `capture-health.json`
  counts it when the capsule is already finished.
