---
section: Fixed
---
- **A webhook or alert delivery no longer reads the receiver's reply body.** Only the status code was used, but a large reply was held in memory until the delivery deadline.
