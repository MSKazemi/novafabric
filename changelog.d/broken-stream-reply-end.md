---
section: Changed
---

- **A streamed reply that breaks, or that you stop reading, is recorded without its unfinished end.**
  Such a reply could end in the start of a secret that no redaction rule recognizes. In the records
  of the OpenAI, Anthropic, Ollama and Bedrock hooks and of `nova api-proxy`, a last word of more
  than three characters is left out unless it is an ordinary word with no name such as `password`
  just before it. The record is marked `io.novafabric.response_truncated` and a mocked replay says
  that the reply is incomplete. Your code still receives every chunk, and a reply the provider
  finished is recorded as before. A mocked replay serves the shortened reply, so a program that acts on the last word can take another branch than the recorded run did.
