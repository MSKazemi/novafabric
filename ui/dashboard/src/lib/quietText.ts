/**
 * Add to an element that gets an accent tint (10% or more), such as the selected row of
 * a list. Faint text on that tint falls below 4.5:1 in the dark theme (3.95:1 on a 14%
 * mix), so inside the element every `--color-text-faint` takes the muted text colour.
 */
export const QUIET_TEXT_ON_TINT = '[--color-text-faint:var(--color-text-muted)]';
