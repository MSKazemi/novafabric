---
section: Fixed
---

- **A permissive mocked replay no longer runs a minimized `messages.stream()` call live.** In a
  minimized capsule (an internal, experimental format), an Anthropic `messages.stream()` call is
  now answered without the network, including in capsules already written that name the dropped
  marker among their withheld fields.
