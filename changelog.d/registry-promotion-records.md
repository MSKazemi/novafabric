---
section: Fixed
---

- **A promotion forced past a policy denial is recorded as forced for every asset type.** Only
  agents were marked `forced_promotion`; a model or other asset promoted with `--force` over a
  `promote` policy denial read as an ordinary promotion.
- **An overtaken maker-checker proposal no longer blocks the asset, and there is one open proposal
  per version.** A proposal whose target stage had already been passed by `nova promote direct`
  could never be approved, yet `nova promote propose` refused to replace it; it is now superseded.
  Two makers proposing at the same moment, or a refused approval returning after a newer proposal,
  left two open proposals.
- **A pending protected-label move no longer overwrites a newer one.** If the label was
  unprotected, moved and protected again while a move was pending, approving the old move put it
  back. Approval is now refused; reject the move and propose it again.
