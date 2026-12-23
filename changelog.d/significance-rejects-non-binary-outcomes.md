---
section: Fixed
---

- **`significance_diff` refuses outcomes other than 0 or 1.** It now raises `ValueError` for
  such a value on either side; before, `[2, 0, 0]` was counted as 2 passes of 3.
