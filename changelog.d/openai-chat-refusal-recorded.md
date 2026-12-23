---
section: Fixed
---

- **An OpenAI chat refusal is no longer dropped** (works today). The SDK hooks and
  `nova api-proxy` record the refusal text in `extensions["io.novafabric.refusal"]`, streamed or
  not, and mocked replay serves it back as `message.refusal`. The record's `status` stays
  `success` and `content` stays null, as the provider sent them. A Responses API stream that ended
  before its terminal event now keeps the refusal text too. A capsule recorded earlier does not
  hold the text; re-capture it.
