---
section: Changed
---
- **`--runner kubernetes` refuses an option name it does not know.** A misspelt option, such as
  `security_profil=restricted`, was ignored and the Job ran without the hardening. The run now
  fails before anything is submitted (`WorkloadNotStarted`, exit code 127) and names the option.
  Upgrade: check the `--runner-option` names in your Kubernetes invocations against the table in
  the operator guide, and remove or correct any other name.
