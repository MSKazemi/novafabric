---
section: Security
---

- **`nova serve` bounds more of the text a request sends (works today).** A path over 4,096
  characters or 128 segments is refused with 400 before it is resolved, and a date over 64
  characters is refused with 422 before it is parsed. An error text over 32,768 characters is cut
  before it is redacted and logged: whole lines of its start and end are kept, so no line
  that holds a secret is cut in two, and the log still names the type of the exception.
