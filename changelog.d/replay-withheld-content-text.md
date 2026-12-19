---
section: Changed
---

- **`nova replay --permissive` now says when a model call it cannot serve had its content
  withheld.** For a record whose content the capsule does not store (a minimized record,
  an internal, experimental format), the
  `model_surface_not_servable` divergence states that the content was
  withheld, besides saying that the call was not served from the capsule and how many calls
  were counted live. The verdict and what runs live are unchanged.
