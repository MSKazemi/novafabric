---
section: Fixed
---

- **The trace tabs no longer turn a missing value into a fact** (works today). A call without a
  recorded duration, or with one withheld by a content policy, read "0ms" and lowered the
  average; one without a status was drawn as failed; a completion or result cut at 500 characters
  did not say so; spans that could not be drawn were left out silently. A message whose content is
  a list, as several providers send it, made the whole trace view fail.
- **The topology viewer keeps its page and its links** (works today in the viewer's source; the
  bundle that `nova serve` ships must be rebuilt to get it). Choosing a cluster on a machine without
  WebGL left an empty page. A cluster that closed again lost its links, label and size. A server
  that lacks only the links route was reported as having no topology. Resuming live in the 3D view
  now reads the newest window. The cluster table can be sorted and opened with the keyboard.
- **Saved views and the evidence cart** (experimental): the saved-views bar no longer says
  "none saved", or saves in the browser, before the server has answered, and exporting a cart
  keeps the keyboard focus in the panel.
