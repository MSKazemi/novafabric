---
section: Security
---

- **A value in cp1252 curly quotes, and UTF-16 text with a byte-order mark, are now masked.** A
  password written between curly quotes in a Windows code page, and a log or text file written as
  UTF-16 (as PowerShell redirection does), were stored as written. Only the value changes; the file
  keeps its encoding. UTF-16 without a byte-order mark, or over 64 MiB, is still not read.
