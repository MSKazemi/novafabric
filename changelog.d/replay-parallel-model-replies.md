---
section: Fixed
---

- **Mocked replay no longer serves one recorded model reply to two parallel threads.** Calls from
  several threads now take the recorded replies one at a time; before, two could get the same
  reply while another was never served, with no divergence reported.
