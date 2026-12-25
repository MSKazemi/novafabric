/**
 * How far a reporting deadline is from now. One rule for the Incidents list and for the
 * record of one incident, so the two never disagree about the same deadline.
 */

/** The time between now and the deadline, as `3d 4h`, `5h 20m` or `12m`, and on which side it is. */
export function untilDeadline(deadlineIso: string, nowMs: number): { span: string; overdue: boolean } {
  const secs = (new Date(deadlineIso).getTime() - nowMs) / 1000;
  const a = Math.abs(secs);
  const d = Math.floor(a / 86400);
  const h = Math.floor((a % 86400) / 3600);
  const m = Math.floor((a % 3600) / 60);
  return { span: d > 0 ? `${d}d ${h}h` : h > 0 ? `${h}h ${m}m` : `${m}m`, overdue: secs < 0 };
}

/** The countdown of a list row: the time left, or the time since with "overdue". */
export function countdown(deadlineIso: string, nowMs: number): { text: string; overdue: boolean } {
  const { span, overdue } = untilDeadline(deadlineIso, nowMs);
  return { text: overdue ? `${span} overdue` : span, overdue };
}
