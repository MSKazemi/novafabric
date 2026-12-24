---
section: Fixed
---

- **Dashboard text and chart colours that were too faint now meet WCAG AA in both themes.** Agent
  names in the trace views (1.6:1 at worst in the light theme), accent text on its own tint in the
  light theme, faint text in selected rows in the dark theme, the `archived` badge, the old value in
  a version comparison, the *copy JSON* button and the replay result status are at least 4.5:1. The
  waterfall's model and tool bars and the p95 line on the Analytics tab are at least 3:1. The light
  green, cyan, amber and rose accents are slightly darker for this. The lineage minimap follows
  the light theme instead of staying dark, and the Lineage tab's *Show* list has its background
  back. Badges in tinted boxes (the Capture notice, the Sigstore result, replay comparison rows) and, in
  the live topology viewer, the selected view button, treemap labels, error text and time slider
  labels are at least 4.5:1 as well. A test now also stops new hard-coded palette colours and undeclared colour tokens.
