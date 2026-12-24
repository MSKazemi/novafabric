---
section: Added
---

- **`nova prompt register` warns when the text holds invisible or direction-changing Unicode.** One
  line on stderr gives the number, the code points and the first line, never the text; the exit code
  stays `0`. Characters that Persian, Arabic, Hindi or emoji text needs are not reported, and comments
  and look-alike letters are not searched. `nova prompt get` spells these characters as escapes on a
  terminal.
