---
section: Changed
---

- **More views say when a score figure rests on imported or disagreeing scores** (experimental). The
  documents of `nova drift collect --json` and the console's query panel and dashboard widgets carry
  the note in the optional field `score_caveats`. `nova drift detect` and
  `nova drift silent-failure` print the note of the document they are given. `nova experiment
  compare`, its console view and the console score list say how many of the scores were imported
  human scores.
