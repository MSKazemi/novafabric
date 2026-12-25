---
section: Fixed
---

- **The command lines the server writes can be pasted into a shell as they are.** `nova serve` and the
  API server show an equivalent `nova` command for an action, in answers and in the dashboard audit
  log. A value in such a line, for example an asset name or a run id that comes from an imported
  capsule, is now quoted, an argument that starts with `-` follows `--`, and a value the server does
  not know is a visible `<placeholder>`. Before, some lines held the value as it was, so shell
  syntax in a name reached the shell. A value no longer breaks a
  `POST /v0/…` line. A `<placeholder>` with more of the command after it is quoted, so that a shell
  does not read its `>` as a redirection to the next word. The commands on the dashboard pages follow
  the same rule. The names and fields of the audit records are unchanged.
- **A control character in a value is written as an escape in a line to copy.** A terminal acts on
  such a character before the shell sees the quotes around it, so a name with one could run a command
  when the line was pasted. The server and the dashboard page now write such a value as `$'…'`, which
  bash and zsh read back as the same value.
- **Those lines name commands and options that exist.** The evaluation line is `nova eval agent`, the
  approval line uses `--approver`, and the lines for `nova capsule delete`, `nova score submit`,
  `nova incident open`, `nova policy sign`, `nova export-evidence`, `nova export-examiner`,
  `nova export-ropa`, `nova export-nist-rmf`, `nova dashboard apply` and
  `nova kg entity-queue approve` include the options they require.
