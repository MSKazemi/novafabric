---
section: Changed
---

- Dashboard: the run actions (replay, dry-run, semantic, exact, redact, delete) are disabled, with the
  reason and the equivalent `nova` command, when the server's `GET /api/version` capability list says
  it does not serve the run routes. A server without `/api/version`, or an answer the console cannot
  read, leaves them enabled as before, and the server still decides each request (#283).
- Dashboard: the backup card, the query panel, the replay workspace, the trust radar, the redaction
  X-ray and the run forensics timeline no longer call a route the server says it does not serve; they
  show the shared "not available here" state instead (#283).
- Dashboard: a capability state the console read earlier but could not re-read is now shown as stale.
  The console re-reads `/api/version` when the page is shown again or the browser comes back online,
  at most once every 30 seconds; a stale control stays enabled and says why (#283).
- Dashboard: a run action the server refuses (HTTP 401/403) reads as a refusal and one it does not
  have (HTTP 404/501) reads as not available, each with the equivalent `nova` command; the forensics
  timeline, the replay workspace, the query panel and the secret scan say a refusal the same way (#283).
- Dashboard: the command palette shows each view's `nova` command beside it where one exists, and
  finds a view by that command. "About this console" shows the frontend build digest, a sha256 over
  the dashboard's build inputs that tells two builds of the same release apart (#283).
- Dashboard: the trust radar and redaction X-ray panels name `nova trust-radar --capsule CAPSULE_DIR`
  and `nova redaction-xray --capsule CAPSULE_DIR`; the command they showed before passed a run id
  where the CLI reads a JSON file (#283).
- Dashboard command builder: options whose values are a fixed list (for example `nova replay --mode`)
  offer that list again; with Typer 0.29 the registry generator had recorded them as free text.
