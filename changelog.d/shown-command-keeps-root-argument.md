---
section: Fixed
---

- **A command line shown to a non-admin keeps an argument that is the root directory.** Such a
  line shows a server path by its last component. A value such as `/..` has none, so the argument
  disappeared from the line to copy, and the next word took its place. It is now shown as `/`. A last
  component that starts with `=` gets `./` before it, because zsh reads `=ls` as the path of `ls`.
