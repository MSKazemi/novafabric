---
section: Fixed
---

- **The MCP `replay_support` tool (experimental) reads at most 512 KiB of `capsule.yaml`, and 1 MiB
  each of `replay.yaml` and `env.lock`.** For a larger file every mode is `unknown`
  (`input_too_large`), instead of a call that could run past its time limit. With a larger
  `capsule.yaml` the seal is not checked either (`seal.state: not_checked`); `verify_capsule` checks
  it. The other tools are unchanged.
