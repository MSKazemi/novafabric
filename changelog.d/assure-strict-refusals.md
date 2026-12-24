---
section: Changed
---

- **`nova assure --strict` refuses more, and gives a reason for each refusal.** Beside a file the seal
  does not cover, it now exits `1` on a capsule with no seal, on a seal whose signer no `ca_bundle` in
  `novaseal.yaml` vouches for, and on a suspected jailbreak recorded as allowed. The JSON report adds
  `strict_refusals` (`code` and `reason`), empty without `--strict`. **A gate that already uses
  `--strict` must seal its capsules and set `ca_bundle`**, or it starts to fail. The default run is
  unchanged. `--strict` still cannot see an event that was never written, or that a capsule is of
  another run than the one you expect. See [`nova assure`](docs/cli-reference.md). (Works today.)
