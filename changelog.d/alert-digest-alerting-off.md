---
section: Fixed
---

- **The alert digest no longer reads as "nothing happened" when alerting is off (#276).** With no
  `NOVA_ALERTS_*` endpoint the built-in sources record no alert. The digest's JSON now carries an
  additive `notes` list saying so, and the HTML/PDF export and the Reports tab show it. CSV output
  is unchanged and carries no note.
