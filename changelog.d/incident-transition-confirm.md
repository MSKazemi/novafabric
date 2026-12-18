---
section: Changed
---

- **Dashboard: an incident status change is previewed and confirmed (#276, experimental).**
  **→ reported** and **→ closed** used to take effect on one click, and cannot be undone. A dialog
  now shows the incident, the change, the request it sends and the nearest terminal command, with
  focus on **Cancel**. A refusal from the server stays on screen and the list is read again, and
  keyboard focus stays on the row. The server's `operate` scope check is unchanged.
