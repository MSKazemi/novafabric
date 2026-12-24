---
section: Fixed
---

- **The pages about replaying agent tools say what a replay does not do.** The CLI reference called OpenAI Agents SDK,
  Google ADK and LangChain tool calls "replayable offline". A mocked replay serves the recorded results of those tools,
  but it runs your script again: every other tool runs live, and network connections are observed, not blocked. The
  README and the platform-team page now call `nova replay --mode forensic` a check of the capsule, not a replay.
