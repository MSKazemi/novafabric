/**
 * The open-incident number beside the view's name. A capped list counts only the newest
 * incidents, so its number is a lower bound ("3+"), and none open in it establishes nothing.
 */
export function openIncidentBadge(
  incidents: ReadonlyArray<{ status: string }>,
  truncated: unknown,
): number | string | undefined {
  const open = incidents.filter((i) => i.status !== 'closed').length;
  if (truncated !== true) return open;
  return open > 0 ? `${open}+` : undefined;
}
