---
section: Fixed
---

- **The demo device sign-in refuses a body it cannot use with `400`.** A field over 2048
  characters, text with no UTF-8 form, or `roles` that is not a short list is now refused.
  These routes exist only with `demo_device_grant` on.
