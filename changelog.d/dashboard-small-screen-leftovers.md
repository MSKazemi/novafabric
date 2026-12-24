---
section: Fixed
---

- **Runs with the same name can be told apart in the Diff tab.** Suggested pairs, recent runs and the
  run list behind "Compare against…" show the short run id and the start time under the name; the full
  id is in the text a screen reader gets.
- **Dashboard charts are readable on a phone.** Analytics, report and widget charts are drawn at the
  width they have instead of being scaled down, so their axis text keeps its size. The knowledge
  graph's alias fields stack, and the Home cards of one row start at the same height.
- **The lineage graph shows which node has the keyboard focus.** The outline was removed by the graph
  library's stylesheet; it now stands out from the dark canvas in both themes.
- **Long commands and counts stay on a phone's screen.** The copyable commands in the knowledge graph,
  Lineage and Governance panels wrap, and so do the change counts of a structural diff. The topology
  page has a heading, and the retry button of a failed eval trend is announced by the text it shows.
