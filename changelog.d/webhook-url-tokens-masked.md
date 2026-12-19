---
section: Changed
---

- **Webhook API answers mask every part of the URL that can carry a token.** Beside a password,
  creating, listing, reading and updating a webhook now show `***` for a user name given on its
  own, each path segment, each query value and the fragment. Scheme, host, port and query names
  stay. Sending the masked URL back unchanged keeps the stored one; a URL that still holds `***`
  is otherwise refused with 400, on create too. Deliveries use the full URL.
