/**
 * The edge of a form field (text input, select, textarea) — one definition for
 * every field in the dashboard.
 *
 * WCAG 2.2 SC 1.4.11 (non-text contrast) asks for 3:1 on the visual boundary
 * that identifies a control. A field's border is that boundary, so its resting
 * colour is `--color-border-control`, which reaches at least 3:1 against the
 * field fill and every surface a field sits on, in every theme and accent
 * (gated in tests/unit/design-token-contrast.test.ts). Focus turns the edge to
 * the accent, gated at 3:1 too.
 *
 * Panels, cards, table rules and dividers keep `--color-border`: they are
 * decoration, which SC 1.4.11 does not cover. Do not use these constants on
 * them.
 */

/** Resting edge colour of a field, for components that set `border` and switch colours themselves (e.g. an invalid state). */
export const FIELD_BORDER_COLOR = 'border-[var(--color-border-control)]';

/** The whole field edge: 1px border in the control colour, accent while focused. */
export const FIELD_EDGE = 'border border-[var(--color-border-control)] focus:border-[var(--color-accent)]';
