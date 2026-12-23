---
section: Changed
---

- **The data residency page now says what verifiable EU data-location evidence would need.**
  [`docs/ops/data-residency.md`](docs/ops/data-residency.md#what-verifiable-eu-data-location-evidence-would-need)
  lists the scope, the ways a copy or an access path can leave the EU, and the evidence each needs.
  NovaFabric does not collect or verify that evidence (future design). The jurisdiction router's
  cross-backend `apply_identical` error now speaks of configured backends instead of a "region".
