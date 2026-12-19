---
section: Fixed
---

- **`novafabric-spool-forwarder --create-stream` refuses a stream that does not keep what it
  acknowledges** (experimental). An existing stream with interest retention, a per-subject
  message limit or memory storage could acknowledge an event and then not keep it, while the
  forwarder deleted the event from its spool. The forwarder now exits `1` at start, leaves the
  spool and the stream unchanged, and names the setting. To upgrade, use a stream with file
  storage, limits retention and no per-subject limit. The check runs at start and only with
  `--create-stream`: behind a leaf node the forwarder cannot read the stream's settings, so
  confirm them with `nats stream info` ([HPC guide](deploy/hpc/README.md)).
