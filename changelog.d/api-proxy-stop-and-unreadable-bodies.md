---
section: Fixed
---

- **`nova api-proxy` records the calls still open when it is stopped.** SIGTERM, SIGINT or SIGHUP in the middle of an
  answer left no record of the call, although the client already had part of the stream. The part the client got is now
  recorded with `io.novafabric.stream_complete: false`, and a call without an answer as `NoResponse`. The exit code after
  SIGTERM is 143 and after SIGHUP 129; in a systemd unit of your own, set `SuccessExitStatus=143`.
- **A body `nova api-proxy` cannot read no longer costs the client its answer.** A request nested very deeply, or an
  answer whose `content` is not a list, closed the client's connection without a response. A streamed tool call with
  `"index": null` no longer empties the recorded answer, and a `PUT` or `DELETE` is forwarded with its body.
