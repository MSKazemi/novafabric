---
section: Security
---

- **The secret scan reads UTF-16 text that has no byte-order mark.** A log or text document written that way was
  read as a binary, so its values were not masked. It is now masked in its own encoding, like UTF-16 with a mark,
  also when it is cut inside a character, holds half a surrogate pair, or was appended on a new line to a log
  that starts as plain text. Not covered: without a mark, text whose first 4096 bytes are mostly non-Latin
  characters, or short output heavy with terminal colour codes; UTF-16 that starts in the middle of a line;
  a value in plain text appended after UTF-16 that itself holds a value to mask; files over 64 MiB; and capsules
  already written.
