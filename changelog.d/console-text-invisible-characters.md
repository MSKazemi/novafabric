---
section: Fixed
---

- **Text that the console shows to a role below `admin` is masked also when it holds invisible
  characters.** E-mail addresses, credentials and server paths are now recognised when they contain
  zero-width, bidirectional or other format characters. Words that nothing is masked in are shown as
  written, so scripts and emoji that need such characters are not changed. What is stored is not
  changed.
