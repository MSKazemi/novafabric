---
section: Fixed
---

- **OpenLineage delivery no longer follows redirects, and reports one as a failure.** A 301, 302 or 303
  turned the POST into a GET without a body: the event was dropped, and `nova lineage emit-openlineage`
  reported it delivered. Point `OPENLINEAGE_URL` / `--output` at the final URL.
- **A free-text argument is no longer part of the OpenLineage job name.** A second argument with
  whitespace (for example a prompt) is left out, so `claude "<prompt>"` is the job `claude`.
- **Model and tool call events re-emitted to the spool carry the time of the call**, not the time of
  re-emission at the end of the run.
