---
section: Fixed
---

- **A streamed OpenAI or Anthropic call now records the messages that were sent.** The record was
  built when the stream ended, so messages appended to or edited in the same list while the reply
  was read (a chat loop's history) were recorded as sent, and mocked replay then reported a changed
  request. A request passed as a generator is still recorded without its messages.
