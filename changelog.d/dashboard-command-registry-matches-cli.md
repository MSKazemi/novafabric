---
section: Fixed
---

- **The dashboard command registry matches the CLI.** The command builder now asks for the version that
  `nova label set`, `nova toolschema deprecations` and `nova dataset provenance-card` require, and offers the one of
  `nova eval card new`. `nova rebuild-metadata-db` is counted as a command (395 in total) and its form no longer
  offers an option or a default the command refuses. `nova inspect` is listed under the Registry tab, and
  `nova view list`, `save` and `rm` under the saved views of the Runs tab. `nova server issue-token`
  and `revoke-token` are no longer listed under the Admin tab, whose token panel manages `nova serve`
  tokens.
