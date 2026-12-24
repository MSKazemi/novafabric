---
section: Fixed
---

- **Gemini and Vertex model-call records name the model and carry the reported token usage.** They
  said `unknown` and 0 tokens. The requested model is now read from the URL path, and the reported
  model and counts from the reply's `modelVersion` and `usageMetadata`, including cached and thinking
  tokens in `nova.usage`, for calls captured over HTTP and through `nova api-proxy`. A count the
  reply did not send is absent from `nova.usage`; the `gen_ai.usage.*` fields stay 0 for it.
  Because these calls now name a model, `nova cost estimate` can price them. Existing capsules are
  unchanged.
