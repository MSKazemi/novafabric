/** An id for a narrow place: the first `max` characters, with "…" only when something was cut. */
export function shortId(id: string, max: number): string {
  return id.length > max ? `${id.slice(0, max)}…` : id;
}
