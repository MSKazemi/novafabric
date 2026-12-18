---
section: Fixed
---

- **Dashboard: the Alerts tab no longer shows zero as an all-clear when alerting is off (#276,
  experimental).** With no `NOVA_ALERTS_*` endpoint the built-in sources record no alert, yet the tab
  showed `0` critical and said events were "recorded locally but not delivered". A zero now reads
  *unknown*, other counts read *at least N*, and the text says an empty feed does not mean nothing
  failed. To have failures recorded, set an endpoint for the server and for the commands that raise
  alerts.
- **Dashboard: Back returns to Alerts after following an alert's evidence link (#276).** The link
  replaced the Alerts history entry, so Back left the dashboard, and keyboard focus was lost. The jump
  is now a history entry, Back and Forward switch tabs, and focus moves to the main region. A
  keyboard-only journey against a real `nova serve`, at desktop and phone width, covers it.
