---
section: Fixed
---
- Console charts no longer draw data that is not there. A line now breaks where a value is missing
  instead of joining the two sides, a value with no neighbour is shown as a point, and the Analytics
  charts keep the days that had no runs in their place on the time axis.
- The day strip above the run list keeps days without runs in their place, and no longer draws a
  small bar for a count of zero, which on the failed view showed failures on days that had none.
