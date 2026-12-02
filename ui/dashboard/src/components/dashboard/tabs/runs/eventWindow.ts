/**
 * The slice of a long event list the Events view mounts: rows `[start, end)`,
 * never more than `max` of them, whatever the run holds. Pure functions so the
 * bounds can be tested without rendering.
 */
export interface RowWindow {
  start: number;
  end: number;
}

/** `w` kept inside `[0, len]`, with `start <= end` and at most `max` rows. */
export function clampWindow(w: RowWindow, len: number, max: number): RowWindow {
  const end = Math.min(Math.max(w.end, 0), len);
  const start = Math.max(0, Math.min(w.start, end), end - max);
  return { start, end };
}

/**
 * The smallest move of `w` that brings row `idx` in. A row below the window
 * extends it downwards (dropping rows at the top once it holds `max`); a row
 * above it moves the start up (dropping rows at the bottom). `idx` outside the
 * list leaves the window as it is.
 */
export function windowIncluding(w: RowWindow, idx: number, len: number, max: number): RowWindow {
  const c = clampWindow(w, len, max);
  if (idx < 0 || idx >= len) return c;
  if (idx < c.start) return { start: idx, end: Math.min(c.end, idx + max) };
  if (idx >= c.end) return { start: Math.max(c.start, idx + 1 - max), end: idx + 1 };
  return c;
}

/** Up to `page` more rows below the window; rows at the top are dropped past `max`. */
export function showLater(w: RowWindow, len: number, page: number, max: number): RowWindow {
  const c = clampWindow(w, len, max);
  const end = Math.min(len, c.end + page);
  return { start: Math.max(c.start, end - max), end };
}

/** Up to `page` more rows above the window; rows at the bottom are dropped past `max`. */
export function showEarlier(w: RowWindow, len: number, page: number, max: number): RowWindow {
  const c = clampWindow(w, len, max);
  const start = Math.max(0, c.start - page);
  return { start, end: Math.min(c.end, start + max) };
}
