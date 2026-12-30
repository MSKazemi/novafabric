/** Shown where a figure has nothing to open: say so instead of implying a drill-down (#276). */
export const OBJECT_STORE_LIMIT =
  'No drill-down: chunks and size total chunk files in the local folder, which NovaFabric does not write. WORM score, chain head and put p99 are not collected, so none is shown.';
export const DOCTOR_LIMIT = 'No drill-down: each row is all the server returns for a check.';
export const wormCheckLimit = (bucket: string) =>
  `No drill-down: the check reads the default Object Lock retention of bucket ${bucket} once, when the button is pressed. It reads no object and keeps no history.`;
export const COLLECTOR_LIMIT =
  'No drill-down: these figures are the external writer’s own summary, with no events behind them to open.';
