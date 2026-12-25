---
section: Added
---

- **Twelve read commands can run from their form in the dashboard (experimental).** On a server started with
  `nova serve --experimental --console-read`, the Commands tab's form of `nova label get`, `list`, `history` and
  `status`, `nova prompt get`, `history` and `diff`, `nova annotate queue list`, `nova eval score config list`,
  `nova pricing show`, `nova session list` and `nova view list` has a **Run on the server** button. The result
  appears below the form as a table, a list of fields, a pass or fail line with its reasons, or the raw JSON, and
  the form's command line is then the one that prints the same result. Run reads only and sends only the values the server takes; an option that exists only in the terminal turns
  Run off and is named. A refusal, a timeout, a busy server and a result that is too large each have their own
  words, and a cancelled run shows nothing. On any other server the forms stay copy only. The Coverage view marks
  the forms that can run. See `docs/dashboard.md`, "Run on the server".
