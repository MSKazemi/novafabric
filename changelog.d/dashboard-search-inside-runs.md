---
section: Added
---

- **The Runs tab can search inside the stored text of runs (experimental).** A new **Search
  inside runs** button opens a panel that does what `nova search <text>` does: it shows, for
  each run that matches, the stream, record and line of each match and a piece of the text
  with the matched words marked. A result opens the run. The panel says when the list was
  cut, when a run has more matches than shown, and when runs are only partly indexed, so an
  empty result is not read as "not there". A refused query, a server without the full-text
  index and a refused token are each named. It reads only, and the searched text is not put
  in the address bar. It cannot restrict the search to one stream or rebuild the index; both
  stay in the CLI. `nova search` is counted as on a screen, marked limited, in the command
  coverage.
