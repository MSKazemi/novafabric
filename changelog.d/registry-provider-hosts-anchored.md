---
section: Fixed
---

- **A look-alike URL is no longer recorded as a model call to OpenAI, Anthropic, Cohere, Together, Mistral or Replicate.** The shipped URL registry matched these providers' host names anywhere in a URL. It now matches the provider's own host at the start of the URL, so a URL that only contains the name in its path, query, userinfo or fragment, or that continues it as a longer host name, is not classified. The same host in another spelling (upper case, a trailing dot, an explicit `:443`, plain `http`, or credentials before the host) is still classified. A call to the official host on another port is no longer classified; a custom base URL was never classified and still is not.
