/** Shown where a figure has nothing to open: say so instead of implying a drill-down (#276). */
export const OBJECT_STORE_LIMIT =
  'No drill-down: chunks and size total chunk files in the local folder, which NovaFabric does not write. WORM score, chain head and put p99 are not collected, so none is shown.';
export const DOCTOR_LIMIT = 'No drill-down: each row is all the server returns for a check.';
export const wormCheckLimit = (bucket: string) =>
  `No drill-down: the check reads the default Object Lock retention of bucket ${bucket} once, when the button is pressed. It reads no object and keeps no history.`;
export const COLLECTOR_LIMIT =
  'No drill-down: these figures are the external writer’s own summary, with no events behind them to open.';
export const HEALTH_LIMIT =
  'No drill-down: these say that a key folder exists, that an opa program is on the server’s PATH and that a signing profile loads. Nothing is signed or evaluated to check them.';
export const ANALYTICS_LIMIT =
  'No drill-down from these tiles: they sum the runs index over the chosen days, and the charts and table under them show each day. Failed is every recorded status other than success. Calls are the counts each run recorded. Worst daily p95 is the highest day’s value, from few runs on a quiet day; a run with no recorded duration is left out.';
export const ADAPTER_LIMIT =
  'No drill-down: “installed” says that the framework’s package is in the server’s Python environment, not that any run was captured through it.';
