/** An id for a narrow place: the first `max` characters, with "…" only when something was cut. */
export function shortId(id: string, max: number): string {
  return id.length > max ? `${id.slice(0, max)}…` : id;
}

/**
 * An id for telling runs apart: its first eight and last four characters. Runs made close
 * together share their first characters (the id starts with the time, or with a common name).
 */
export function shortIdBothEnds(id: string): string {
  return id.length > 13 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id;
}
