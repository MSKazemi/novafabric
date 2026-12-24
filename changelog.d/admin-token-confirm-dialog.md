---
section: Fixed
---

- **The Admin tab's token confirmations work with a keyboard and a screen reader.** *Issue new token?*
  and *Revoke token?* were a plain overlay; they now use the dashboard's confirm dialog, with a dialog
  role, focus kept inside, **Escape** to cancel and focus returned to the button that opened it. The
  dialog stays open until the server has answered.
