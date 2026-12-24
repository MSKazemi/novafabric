---
section: Fixed
---

- **A `per_image` price is no longer multiplied by the number of image tokens.** A call with
  765 image tokens at 0.04 USD per image was estimated about 30 USD too high. Capsules record
  image tokens, not a number of images, so a `per_image` price is now left out of the estimate,
  and a call whose only price is `per_image` is unpriced. To price image tokens, set the `image`
  price's unit to `per_1k` or `per_1m` in the catalog file. Costs already recorded in capsules
  are not changed.
