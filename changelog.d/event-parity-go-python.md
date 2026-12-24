---
section: Fixed
---

- **The Go envelope code keeps what it does not know, as the Python code does.** `FromCloudEvent` and
  `ToCloudEvent` dropped every CloudEvents extension attribute without an envelope field, such as
  `tracestate` or `partitionkey`; they now forward it. Decoding and encoding an `EventEnvelope`
  dropped unknown top-level fields, read a field named `Run_ID` as `run_id`, and rounded large
  integers in `cloudevents_extensions`; the fields are now kept in `UnknownFields` and written again.
  Upgrade step for Go callers: numbers in `CloudEventsExtensions` decode as `json.Number` instead of
  `float64`, and `ToCloudEvent` returns `ErrInvalidExtension` for a value CloudEvents cannot carry.
- **`cloudevents_extensions` can no longer set an envelope attribute.** With a null `tenant_id`,
  Python's `to_cloudevents` took `novatenant` from it, and the reader then assigned the event to that
  tenant. A `null` extension attribute is now read as unset, as CloudEvents requires.
- **Spool events are readable by the Go side in more cases.** `nova capture --emit-spool` wrote a
  recorded call time in any ISO 8601 form, `NaN` as a bare word, and its own times without
  milliseconds. Times are now RFC 3339, with milliseconds when taken at emission, and `NaN` and
  infinities in a payload are `null`. An event with `NaN` used to be published under
  `<prefix>.unknown` instead of its run.
