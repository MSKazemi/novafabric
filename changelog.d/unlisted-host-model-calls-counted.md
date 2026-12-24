---
section: Fixed
---

- **A model call to a host the URL registry does not list no longer leaves the capsule looking
  complete (experimental).** Embeddings, Gemini, Vertex AI and raw HTTP model calls to a self-hosted
  server, a gateway or a custom `base_url` left no trace, and `nova capture` said that nothing was
  recorded. Such a call is now counted as a missing model call in `capture-health.json`, in
  `replayability.json` (`partial`), by `nova capture` and by `nova evidence completeness`. Only the
  count is kept: no host, path or content. `nova capture --require-replayable` therefore fails for
  such a run. A token count, a tokenizer request and an upload of a finished call to a logging service
  do not count. To record the calls, add the host to your URL registry.
