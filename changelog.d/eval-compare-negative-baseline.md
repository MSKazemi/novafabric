---
section: Fixed
---

- **`nova eval compare` shows the right sign in `Rel Δ%` for a negative baseline.** A drop from
  -0.5 to -0.6 was shown as `+20.00%`, and a drop from 0 as `+inf%`; they are now `-20.00%` and
  `-inf%`. The verdict and exit code were already right.
