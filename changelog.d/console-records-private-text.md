---
section: Security
---

- **The run-record panels of the dashboard no longer print an address in a turn id or identity, or a
  common key shape in a model, organisation or ODD text** (experimental). In *Records of a run* and
  the human-oversight records, a turn id or an identity with an `@`, and a model id, checkpoint id,
  organisation, model reference or ODD text that looks like a credential or is a URL with a
  password, is replaced by a short note. Only common key shapes are looked for, and other fields,
  such as a reason or a purpose, are shown as stored. The record itself is still shown, and the
  `nova` commands print the value as stored.
- **A new identity ref with a full-width or small `@` is refused** by `novafabric.hitl`, as one with a
  plain `@` was. Records already stored with one still read.
- **A long run of underscores in a key of an embodied record no longer stops the browser tab.** A key of
  60,000 underscores took about 8 seconds to read; the time now grows with the length only.
