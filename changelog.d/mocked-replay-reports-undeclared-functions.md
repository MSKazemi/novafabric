---
section: Fixed
---

- **A mocked replay now says when the model asked for a function the capsule holds no result for.**
  Such a function runs live if the workload runs it, and the replay said nothing. The fidelity block
  now lists it in an advisory `undeclared_tool_calls` check (experimental) and `nova replay` prints a
  warning naming it. The verdict, status and exit codes are unchanged, so `--require-faithful` still
  passes such a run; `--refuse-undeclared` refuses the reply before the function runs.
