---
section: Fixed
---

- **Text with no UTF-8 form is handled after decoding, not only in the raw request.** The
  server's capsule list, the dashboard's run lists, run detail, run comparison, reports and
  compliance views, and the views that read one run show U+FFFD where a capsule holds half a
  surrogate pair. A run directory whose name is not UTF-8 is left out of the run lists with a
  warning in the log; before, the lists failed. An asset spec
  whose YAML escapes decode to a surrogate is refused with the field's name, also when two escapes
  were meant as one character: write the character itself. Promotion, rollback and approval
  requests check every text field.
