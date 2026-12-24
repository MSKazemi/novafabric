---
section: Fixed
---

- **A failed connection in the dashboard is announced, and the keyboard focus stays where it was.** The
  error on the connect screen was not read out by a screen reader, and **Connect** lost the focus while it
  waited, so a keyboard user started again from the top of the page. The same holds for the `nova doctor`
  button of the Admin tab. The result of `nova doctor` is now announced on the Admin and Ops tabs, and a
  command copied twice is announced twice.
- **On a phone, the Ops tab shows why a check failed.** The check's detail was cut off; it now wraps. The
  top bar wraps too, so `server unreachable` leaves room for the name of the view.
