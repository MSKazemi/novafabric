---
section: Changed
---

- **Webhook API answers show a URL password as `***`.** Creating, listing, reading and updating a
  webhook answer `user:***@host`. Sending that URL back unchanged keeps the stored password; an
  edited URL that still holds `***` is refused with 400. Deliveries use the full URL.
