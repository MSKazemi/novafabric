---
section: Fixed
---

- **Asset registration, promotion and erasure requests answer `422` for text with no UTF-8
  form.** A JSON body with half a surrogate pair in one of their text fields now names the
  field in the refusal.
