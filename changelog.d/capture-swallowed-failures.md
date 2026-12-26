---
section: Fixed
---

- **One damaged installed package no longer cuts the package list in `env.lock` short.** Reading the
  packages stopped silently at the first distribution whose metadata could not be read. That one is
  now left out, the others are listed, and a warning counts what is missing.
- **A tool-capture hook that fails to install when its SDK is imported is no longer silent.** This
  covers the OpenAI Agents SDK and LangChain tool hooks, with and without `--fast-emit`. The failure
  is logged and counted as a lost tool-call record in `capture-health.json`.
