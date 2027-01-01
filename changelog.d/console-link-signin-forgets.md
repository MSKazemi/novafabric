---
section: Security
---

- **A console link with another token starts the browser afresh** *(experimental)*. A `nova serve`
  link that carries another token than the sign-in still live in the browser now forgets the resume
  list, the evidence cart and the last compared pair, and loads the other tabs again.
