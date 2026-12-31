/**
 * Contrast gate for the dashboard colour tokens (issue #267, first slice).
 *
 * Parses `src/styles/tokens.css` (no rendering, no browser), resolves every
 * theme in it (dark, light and the six accent presets in each)
 * and computes the WCAG 2.x contrast ratio for every pairing in PAIRINGS:
 *   - text (body, muted, faint, links, status colours): >= 4.5:1  (SC 1.4.3)
 *   - non-text UI that carries meaning (focus ring, form-field borders,
 *     lineage edge strokes): >= 3:1                              (SC 1.4.11)
 *
 * Translucent backgrounds (`color-mix(in oklab, X N%, transparent)`, the tint
 * pattern used for badges and chips) are composited over the surface they sit
 * on, the way the browser paints them.
 *
 * New colour tokens must be classified: a `--color-*` token that appears in
 * no pairing and not in NOT_GATED fails the test, and so does a theme block
 * this file does not know about (e.g. a future high-contrast theme).
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { agentTextColor, buildAgentColors } from '@/lib/traceUtils';

const STYLES = join(__dirname, '../../src/styles');
const TOKENS_CSS = readFileSync(join(STYLES, 'tokens.css'), 'utf8');
const GLOBAL_CSS = readFileSync(join(STYLES, 'global.css'), 'utf8');

const TEXT = 4.5; // WCAG 2.x SC 1.4.3, normal-size text
const NON_TEXT = 3; // WCAG 2.x SC 1.4.11, UI components and graphical objects

/** The strongest status-colour background mix any component uses under status text. */
const STRONGEST_BADGE_MIX = 20;

/** The strongest accent mix under accent text (hovered buttons), and under a selected row. */
const STRONGEST_ACCENT_MIX = 20;
/** The strongest accent mix that text in the plain accent may sit on; above it, use accent-on-tint. */
const STRONGEST_PLAIN_ACCENT_MIX = 15;
const STRONGEST_ROW_MIX = 14;

const SURFACES = ['bg', 'bg-raised', 'bg-sunken'] as const;
const ACCENTS = ['indigo', 'green', 'violet', 'cyan', 'amber', 'rose'] as const;
const STATUSES = ['success', 'failure', 'pending', 'warning'] as const;
const EDGES = [
  'consumed', 'produced-by', 'replayed-from', 'derived-from', 'evaluated-by',
  'attested-by', 'contains', 'delegated-to', 'spawned', 'depends-on', 'migration-source',
  'member-of-session', 'read-memory', 'wrote-memory',
] as const;
/** What a screen can say about its data, and the colour each name takes. One name per state. */
const STATES = {
  loading: 'text-muted',
  empty: 'text-muted',
  error: 'status-failure',
  denied: 'status-failure',
  partial: 'status-pending',
  stale: 'status-pending',
  'not-verified': 'status-pending',
  captured: 'text',
  derived: 'text-muted',
  unknown: 'text-faint',
  proven: 'status-success',
} as const;
const STATE_NAMES = Object.keys(STATES) as (keyof typeof STATES)[];
/** The strongest mix of its own colour a state name may sit on. */
const STRONGEST_STATE_MIX = 12;
const STATUS_TINT: Record<(typeof STATUSES)[number], string> = {
  success: 'success-tint',
  failure: 'danger-tint',
  pending: 'pending-tint',
  warning: 'pending-tint',
};

const tint = (token: string, pct: number) =>
  `color-mix(in oklab, var(--color-${token}) ${pct}%, transparent)`;

interface Pairing {
  role: string;
  /** Token name without `--color-`. */
  fg: string;
  /** Token name without `--color-`, or a raw CSS colour value. */
  bg: string;
  /** Surface a translucent `bg` is painted over. */
  over?: (typeof SURFACES)[number];
  min: number;
}

/**
 * THE pairing table. Every declared text-on-background combination lives here;
 * add a row when you add a token or start using one on a new background.
 */
const PAIRINGS: Pairing[] = [
  ...SURFACES.flatMap((s): Pairing[] => [
    { role: 'body text', fg: 'text', bg: s, min: TEXT },
    { role: 'muted text', fg: 'text-muted', bg: s, min: TEXT },
    { role: 'faint text (labels, captions, placeholders)', fg: 'text-faint', bg: s, min: TEXT },
    { role: 'link / accent text', fg: 'accent', bg: s, min: TEXT },
    {
      role: `accent text on the strongest accent mix (${STRONGEST_ACCENT_MIX}%)`,
      fg: 'accent-on-tint', bg: tint('accent', STRONGEST_ACCENT_MIX), over: s, min: TEXT,
    },
    {
      role: `accent text on an accent mix (${STRONGEST_PLAIN_ACCENT_MIX}%)`,
      fg: 'accent', bg: tint('accent', STRONGEST_PLAIN_ACCENT_MIX), over: s, min: TEXT,
    },
    // Faint text turns muted there: QUIET_TEXT_ON_TINT in src/lib/quietText.ts.
    {
      role: `quiet text in a selected row (${STRONGEST_ROW_MIX}% accent)`,
      fg: 'text-muted', bg: tint('accent', STRONGEST_ROW_MIX), over: s, min: TEXT,
    },
    { role: 'focus ring (2px outline) and focused-field border', fg: 'accent', bg: s, min: NON_TEXT },
    // A form field's resting border is the boundary that identifies it (SC 1.4.11).
    // `s` covers the field fill (bg-sunken) and the surfaces a field sits on (bg, bg-raised).
    { role: 'form field resting border (input, select, textarea)', fg: 'border-control', bg: s, min: NON_TEXT },
    ...STATUSES.map((st): Pairing => ({ role: `${st} status text`, fg: `status-${st}`, bg: s, min: TEXT })),
    ...STATUSES.map((st): Pairing => ({
      role: `${st} status text on its tint badge`, fg: `status-${st}`, bg: STATUS_TINT[st], over: s, min: TEXT,
    })),
    ...STATUSES.map((st): Pairing => ({
      role: `${st} status text on the strongest badge mix (${STRONGEST_BADGE_MIX}%)`,
      fg: `status-${st}`, bg: tint(`status-${st}`, STRONGEST_BADGE_MIX), over: s, min: TEXT,
    })),
    ...STATE_NAMES.map((n): Pairing => ({ role: `state name: ${n}`, fg: `state-${n}`, bg: s, min: TEXT })),
    ...STATE_NAMES.map((n): Pairing => ({
      role: `state name on its own ${STRONGEST_STATE_MIX}% mix: ${n}`,
      fg: `state-${n}`, bg: tint(`state-${n}`, STRONGEST_STATE_MIX), over: s, min: TEXT,
    })),
    ...EDGES.map((e): Pairing => ({ role: `lineage edge stroke: ${e}`, fg: `edge-${e}`, bg: s, min: NON_TEXT })),
  ]),
  { role: 'button label on accent fill', fg: 'accent-fg', bg: 'accent', min: TEXT },
  { role: 'button label on hovered accent fill', fg: 'accent-fg', bg: 'accent-hover', min: TEXT },
  ...STATUSES.map((st): Pairing => ({
    role: `label on a solid ${st} fill (danger buttons, hovered destructive actions)`,
    fg: 'on-status', bg: `status-${st}`, min: TEXT,
  })),
  { role: 'accent badge text on accent tint', fg: 'accent', bg: 'accent-tint', over: 'bg-raised', min: TEXT },
  { role: 'body text on strong accent tint', fg: 'text', bg: 'accent-tint-strong', over: 'bg-raised', min: TEXT },
  { role: 'faint text on faint tint', fg: 'text-faint', bg: 'faint-tint', over: 'bg-raised', min: TEXT },
];

/** Colour tokens deliberately outside the gate, with the reason. */
const NOT_GATED: Record<string, string> = {
  border:
    'panel, card, table-rule and divider edges only (decoration, outside SC 1.4.11); form fields use border-control, gated above',
  'border-strong': 'decorative divider / hover outline; measured and listed in docs/dashboard.md, below 3:1 (owner decision)',
  'focus-canvas': 'focus on the lineage canvas only, which is dark in both themes; gated against it below',
  'bg-overlay': 'modal scrim; no text is painted directly on it',
  'surface-hover': 'hover feedback on a control already identified by its text',
};

// ─── WCAG 2.x maths ─────────────────────────────────────────────────────────

type Rgba = [number, number, number, number]; // 0-255 channels, alpha 0-1

/** sRGB channel to linear light. WCAG 2.x prints 0.03928; 0.04045 is the sRGB spec value (no 8-bit colour falls between them). */
const linear = (c: number) => {
  const v = c / 255;
  return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
};
const luminance = ([r, g, b]: Rgba) => 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
function contrast(a: Rgba, b: Rgba): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}
/** Paint a translucent colour over an opaque one (source-over, sRGB, as browsers do). */
const over = (top: Rgba, under: Rgba): Rgba => {
  const a = top[3];
  return [0, 1, 2].map((i) => top[i] * a + under[i] * (1 - a)).concat(1) as Rgba;
};

// ─── tokens.css parsing ─────────────────────────────────────────────────────

interface Rule { media: string; selector: string; decls: Record<string, string> }

function parseRules(css: string): Rule[] {
  const rules: Rule[] = [];
  const walk = (text: string, media: string) => {
    let i = 0;
    for (;;) {
      const open = text.indexOf('{', i);
      if (open === -1) return;
      const head = text.slice(i, open).trim().replace(/\s+/g, ' ');
      let depth = 1;
      let j = open + 1;
      for (; depth > 0 && j < text.length; j++) {
        if (text[j] === '{') depth++;
        else if (text[j] === '}') depth--;
      }
      const body = text.slice(open + 1, j - 1);
      if (head.startsWith('@media')) walk(body, head);
      else {
        const decls: Record<string, string> = {};
        for (const d of body.split(';')) {
          const m = /^\s*(--[\w-]+)\s*:\s*([\s\S]+?)\s*$/.exec(d);
          if (m) decls[m[1]] = m[2];
        }
        rules.push({ media, selector: head.replace(/"/g, "'").replace(/\s+/g, ''), decls });
      }
      i = j;
    }
  };
  walk(css.replace(/\/\*[\s\S]*?\*\//g, ''), '');
  return rules;
}

const RULES = parseRules(TOKENS_CSS);
const LIGHT_MEDIA = '@media (prefers-color-scheme: light)';
const AUTO_LIGHT = ":root:not([data-theme='dark'])";
/** The operating system's "more contrast" setting. `:root:root` outranks both light blocks. */
const MORE_CONTRAST = '@media (prefers-contrast: more)';

function block(media: string, selector: string): Record<string, string> {
  const hits = RULES.filter((r) => r.media === media && r.selector === selector);
  expect(hits, `${media} ${selector} in tokens.css`).toHaveLength(1);
  return hits[0].decls;
}
const colourDecls = (decls: Record<string, string>) =>
  Object.fromEntries(Object.entries(decls).filter(([k]) => k.startsWith('--color-')));

const KNOWN_BLOCKS = new Set<string>([
  '|@theme',
  "|[data-theme='light']",
  `${LIGHT_MEDIA}|${AUTO_LIGHT}`,
  `${MORE_CONTRAST}|:root:root`,
  ...ACCENTS.flatMap((a) => [
    `|[data-accent='${a}']`,
    `|[data-theme='light'][data-accent='${a}']`,
    `${LIGHT_MEDIA}|${AUTO_LIGHT}[data-accent='${a}']`,
  ]),
]);

/** Token values for one theme + accent, in cascade order. */
function themeVars(theme: 'dark' | 'light', accent: (typeof ACCENTS)[number]): Record<string, string> {
  const base = block('', '@theme');
  if (theme === 'dark') return { ...base, ...block('', `[data-accent='${accent}']`) };
  return {
    ...base,
    ...block('', "[data-theme='light']"),
    ...block('', `[data-theme='light'][data-accent='${accent}']`),
  };
}

function parseColour(value: string, vars: Record<string, string>, depth = 0): Rgba {
  if (depth > 10) throw new Error(`var() cycle at ${value}`);
  const v = value.trim();
  let m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(v);
  if (m) {
    const h = m[1].length === 3 ? [...m[1]].map((c) => c + c).join('') : m[1];
    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)).concat(1) as Rgba;
  }
  m = /^var\((--[\w-]+)\)$/.exec(v);
  if (m) {
    if (!(m[1] in vars)) throw new Error(`${m[1]} is not declared`);
    return parseColour(vars[m[1]], vars, depth + 1);
  }
  // A colour mixed with `transparent` keeps its own colour and takes the
  // percentage as alpha (CSS Color 5, premultiplied interpolation).
  m = /^color-mix\(in oklab,\s*(.+?)\s+(\d+(?:\.\d+)?)%,\s*transparent\)$/.exec(v);
  if (m) {
    const [r, g, b, a] = parseColour(m[1], vars, depth + 1);
    return [r, g, b, a * (Number(m[2]) / 100)];
  }
  // Two opaque colours mixed in sRGB: a plain average of the channels.
  m = /^color-mix\(in srgb,\s*(.+?)\s+(\d+(?:\.\d+)?)%,\s*(.+)\)$/.exec(v);
  if (m) {
    const [a, b] = [parseColour(m[1], vars, depth + 1), parseColour(m[3], vars, depth + 1)];
    const p = Number(m[2]) / 100;
    return [0, 1, 2].map((i) => a[i] * p + b[i] * (1 - p)).concat(1) as Rgba;
  }
  throw new Error(`unsupported colour value in the contrast test: ${v}`);
}

const tokenValue = (name: string, vars: Record<string, string>) =>
  name.includes('(') ? name : `var(--color-${name})`;

function ratio(p: Pairing, vars: Record<string, string>): number {
  const fg = parseColour(tokenValue(p.fg, vars), vars);
  let bg = parseColour(tokenValue(p.bg, vars), vars);
  if (bg[3] < 1) {
    if (!p.over) throw new Error(`${p.role}: translucent background needs 'over'`);
    bg = over(bg, parseColour(`var(--color-${p.over})`, vars));
  }
  expect(fg[3], `${p.role}: foreground must be opaque`).toBe(1);
  return contrast(fg, bg);
}

// ─── tests ──────────────────────────────────────────────────────────────────

describe('contrast maths', () => {
  it('matches the WCAG reference points', () => {
    expect(contrast([0, 0, 0, 1], [255, 255, 255, 1])).toBeCloseTo(21, 5);
    expect(contrast([255, 255, 255, 1], [255, 255, 255, 1])).toBeCloseTo(1, 5);
    // #767676 on white is the classic 4.54:1 grey.
    expect(contrast([0x76, 0x76, 0x76, 1], [255, 255, 255, 1])).toBeCloseTo(4.54, 2);
  });

  it('composites a translucent tint over its surface', () => {
    expect(over([255, 0, 0, 0.1], [255, 255, 255, 1])).toEqual([255, 229.5, 229.5, 1]);
  });

  it('flags a failing pair (the gate is not vacuous)', () => {
    const vars = { '--color-a': '#777777', '--color-b': '#ffffff' };
    expect(ratio({ role: 'x', fg: 'a', bg: 'b', min: TEXT }, vars)).toBeLessThan(TEXT);
  });
});

describe('tokens.css structure', () => {
  it('has no theme block this test does not know about', () => {
    const unknown = RULES.filter((r) => Object.keys(colourDecls(r.decls)).length > 0)
      .map((r) => `${r.media}|${r.selector}`)
      .filter((k) => !KNOWN_BLOCKS.has(k));
    expect(unknown, 'add the new theme to themeVars/KNOWN_BLOCKS in this test').toEqual([]);
  });

  it('keeps the system light theme identical to the explicit light theme', () => {
    expect(colourDecls(block(LIGHT_MEDIA, AUTO_LIGHT))).toEqual(colourDecls(block('', "[data-theme='light']")));
    for (const a of ACCENTS) {
      expect(block(LIGHT_MEDIA, `${AUTO_LIGHT}[data-accent='${a}']`), a).toEqual(
        block('', `[data-theme='light'][data-accent='${a}']`),
      );
    }
  });

  it('classifies every colour token: gated by a pairing or listed in NOT_GATED', () => {
    const declared = new Set(
      RULES.flatMap((r) => Object.keys(colourDecls(r.decls))).map((k) => k.replace(/^--color-/, '')),
    );
    const used = new Set<string>();
    for (const p of PAIRINGS) {
      for (const v of [p.fg, p.bg, p.over ?? '']) {
        if (!v) continue;
        if (v.includes('(')) for (const m of v.matchAll(/--color-([\w-]+)/g)) used.add(m[1]);
        else used.add(v);
      }
    }
    const unclassified = [...declared].filter((t) => !used.has(t) && !(t in NOT_GATED));
    expect(unclassified, 'add a PAIRINGS row or a NOT_GATED reason').toEqual([]);
    const unknown = [...used].filter((t) => !declared.has(t));
    expect(unknown, 'pairings must name declared tokens').toEqual([]);
  });

  it('draws the keyboard focus ring with the accent token gated above', () => {
    expect(GLOBAL_CSS).toMatch(/:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--color-accent\)/);
  });
});

describe('state names', () => {
  it('declares one token per name, and no other', () => {
    const declared = RULES.flatMap((r) => Object.keys(r.decls)).filter((k) => k.startsWith('--color-state-'));
    expect(declared.sort()).toEqual(STATE_NAMES.map((n) => `--color-state-${n}`).sort());
  });

  it('takes each colour from the token of its meaning, so both themes follow', () => {
    const theme = block('', '@theme');
    for (const n of STATE_NAMES) expect(theme[`--color-state-${n}`], n).toBe(`var(--color-${STATES[n]})`);
  });

  it('keeps the colour of a passed check for "proven" alone, in every theme and accent', () => {
    for (const theme of ['dark', 'light'] as const) {
      for (const a of ACCENTS) {
        const vars = themeVars(theme, a);
        const colour = (t: string) => parseColour(`var(--color-${t})`, vars).join();
        const green = STATE_NAMES.filter((n) => colour(`state-${n}`) === colour('status-success'));
        expect(green, `${theme} ${a}`).toEqual(['proven']);
      }
    }
  });
});

describe('accent presets', () => {
  const PANEL = readFileSync(join(STYLES, '../components/dashboard/AppearancePanel.tsx'), 'utf8');
  const accentOf = (decls: Record<string, string>) =>
    Object.fromEntries(Object.entries(decls).filter(([k]) => k.startsWith('--color-accent') && !k.includes('tint')));

  /** The theme with no `data-accent` on the page: what a user sees who never chose an accent. */
  const defaultVars = (theme: 'dark' | 'light' | 'automatic light'): Record<string, string> => ({
    ...block('', '@theme'),
    ...(theme === 'light' ? block('', "[data-theme='light']") : {}),
    ...(theme === 'automatic light' ? block(LIGHT_MEDIA, AUTO_LIGHT) : {}),
  });
  const THEMES = ['dark', 'light', 'automatic light'] as const;

  it('makes indigo the default accent in the dark, light and automatic themes', () => {
    const dark = { '--color-accent': '#818cf8', '--color-accent-hover': '#a5b4fc', '--color-accent-fg': '#0a0a0c' };
    const light = { '--color-accent': '#4f46e5', '--color-accent-hover': '#4338ca', '--color-accent-fg': '#ffffff' };
    expect(accentOf(block('', '@theme'))).toEqual(dark);
    expect(accentOf(block('', "[data-theme='light']"))).toEqual(light);
    expect(accentOf(block(LIGHT_MEDIA, AUTO_LIGHT))).toEqual(light);
    expect(PANEL).toMatch(/readLocal\(ACCENT_KEY, [^)]*, 'indigo'\)/);
  });

  it('never gives the default accent the colour of a passed check', () => {
    for (const theme of THEMES) {
      const vars = defaultVars(theme);
      const colour = (t: string) => parseColour(`var(--color-${t})`, vars).join();
      for (const t of ['accent', 'accent-hover', 'accent-on-tint']) {
        expect(colour(t), `${theme}: --color-${t}`).not.toBe(colour('status-success'));
      }
    }
  });

  it('shows the same colours without a choice as with indigo chosen, and meets every pairing', () => {
    for (const theme of THEMES) {
      const vars = defaultVars(theme);
      const chosen = themeVars(theme === 'dark' ? 'dark' : 'light', 'indigo');
      for (const t of ['accent', 'accent-hover', 'accent-fg', 'accent-on-tint']) {
        const value = (v: Record<string, string>) => parseColour(`var(--color-${t})`, v).join();
        expect(value(vars), `${theme}: --color-${t}`).toBe(value(chosen));
      }
      const failures = PAIRINGS.filter((p) => ratio(p, vars) < p.min).map((p) => `${theme}: ${p.role}`);
      expect(failures).toEqual([]);
    }
  });

  it('keeps the green a user may have chosen before', () => {
    const green = { '--color-accent': '#c4f0a8', '--color-accent-hover': '#d4f5be', '--color-accent-fg': '#0a0a0c' };
    const lightGreen = { '--color-accent': '#2e6714', '--color-accent-hover': '#265411', '--color-accent-fg': '#ffffff' };
    expect(accentOf(block('', "[data-accent='green']"))).toEqual(green);
    expect(accentOf(block('', "[data-theme='light'][data-accent='green']"))).toEqual(lightGreen);
    expect(PANEL).toMatch(/id: 'green',/);
  });

  it('sets nothing but the accent in a preset, so a preset that is not chosen changes nothing', () => {
    const presets = RULES.filter((r) => r.selector.includes('data-accent'));
    expect(presets).toHaveLength(ACCENTS.length * 3);
    for (const p of presets) {
      const other = Object.keys(p.decls).filter((k) => !/^--color-accent(-hover|-fg|-on-tint)?$/.test(k));
      expect(other, p.selector).toEqual([]);
    }
  });

  it('writes accent text on a tint in the accent itself, except for indigo in the light theme', () => {
    const differs = (['dark', 'light'] as const).flatMap((theme) =>
      ACCENTS.filter((a) => {
        const vars = themeVars(theme, a);
        return parseColour('var(--color-accent-on-tint)', vars).join() !== parseColour('var(--color-accent)', vars).join();
      }).map((a) => `${theme} ${a}`),
    );
    expect(differs).toEqual(['light indigo']);
  });

  // The light indigo is 4.22:1 on a 20% mix of itself, so text there needs --color-accent-on-tint.
  it('writes no text in the plain accent on a strong accent mix', () => {
    const vars = themeVars('light', 'indigo');
    const lowest = (pct: number) => Math.min(...SURFACES.map((s) =>
      ratio({ role: 'x', fg: 'accent', bg: tint('accent', pct), over: s, min: TEXT }, vars)));
    expect(lowest(STRONGEST_ACCENT_MIX)).toBeLessThan(TEXT);
    expect(lowest(STRONGEST_PLAIN_ACCENT_MIX)).toBeGreaterThanOrEqual(TEXT);

    const strongMix = /text-\[var\(--color-accent\)\].*color-accent\)_(1[6-9]|[2-9]\d)%,transparent\)\]/;
    const src = join(STYLES, '..');
    const unsafe = (readdirSync(src, { recursive: true }) as string[])
      .filter((f) => /\.(tsx?|astro)$/.test(f))
      .flatMap((f) => readFileSync(join(src, f), 'utf8').split('\n')
        // A border may be any mix: only a background sits under the text.
        .map((l) => l.replace(/border-\[color-mix[^\]]*\]/g, ''))
        .filter((l) => strongMix.test(l)).map(() => f));
    expect(unsafe, 'use --color-accent-on-tint for the text').toEqual([]);
  });
});

// React Flow's own dark background (`--xy-background-color-default`), in both themes.
const LINEAGE_CANVAS: Rgba = [0x14, 0x14, 0x14, 1];

describe('the lineage canvas', () => {
  it('shows keyboard focus at 3:1 or more', () => {
    for (const theme of ['dark', 'light'] as const) {
      const focus = parseColour('var(--color-focus-canvas)', themeVars(theme, 'green'));
      expect(contrast(focus, LINEAGE_CANVAS), theme).toBeGreaterThanOrEqual(NON_TEXT);
    }
    // One outline rule per thing that takes focus there: nodes, zoom buttons, edges.
    expect(GLOBAL_CSS.match(/\.react-flow [^{]*:focus-visible[^{]*\{[^}]*var\(--color-focus-canvas\)/g)).toHaveLength(3);
  });

  it('draws every edge type at 3:1 or more, in both themes', () => {
    const drawn = parseRules(GLOBAL_CSS).filter((r) => r.selector === '.react-flow.react-flow__edges');
    expect(drawn).toHaveLength(1);
    const dark = themeVars('dark', 'green');
    for (const e of EDGES) {
      const value = drawn[0].decls[`--color-edge-${e}`];
      expect(value, `${e}: the dark theme's colour`).toBe(dark[`--color-edge-${e}`]);
      expect(contrast(parseColour(value, {}), LINEAGE_CANVAS), e).toBeGreaterThanOrEqual(NON_TEXT);
    }
  });
});

describe.each(['dark', 'light'] as const)('%s theme', (theme) => {
  describe.each(ACCENTS)('accent %s', (accent) => {
    const vars = themeVars(theme, accent);
    it('meets WCAG 2.x contrast for every pairing', () => {
      const failures = PAIRINGS.map((p) => ({ p, r: ratio(p, vars) }))
        .filter(({ p, r }) => r < p.min)
        .map(({ p, r }) => `${p.role}: ${p.fg} on ${p.bg}${p.over ? ` over ${p.over}` : ''} = ${r.toFixed(2)}:1 < ${p.min}:1`);
      expect(failures).toEqual([]);
    });

    const surfaces = SURFACES.map((s) => parseColour(`var(--color-${s})`, vars));

    it('keeps every agent name readable, on the page, on its own tint and in a selected row', () => {
      const palette = [...buildAgentColors([...'abcdefghij']).values(), '#6b7280']; // and the no-agent grey
      expect(new Set(palette).size).toBe(11);
      const row = parseColour(tint('accent', STRONGEST_ROW_MIX), vars);
      const failures = palette.flatMap((c) => {
        const fg = parseColour(agentTextColor(c), vars);
        const [r, g, b] = parseColour(c, vars);
        const own: Rgba = [r, g, b, 0x25 / 255]; // the strongest tint the trace views put under it
        return surfaces
          .flatMap((s) => [s, over(own, s), over(row, s)])
          .map((bg) => contrast(fg, bg))
          .filter((x) => x < TEXT)
          .map((x) => `${c}: ${x.toFixed(2)}`);
      });
      expect(failures).toEqual([]);
    });

    it('keeps a status badge readable inside a box tinted with a status colour', () => {
      const layer = (st: string, pct: number, under: Rgba) => over(parseColour(tint(`status-${st}`, pct), vars), under);
      const failures = surfaces.flatMap((s) =>
        STATUSES.flatMap((st) => {
          const fg = parseColour(`var(--color-status-${st})`, vars);
          // [box, badge]: the capture notice and the Sigstore result; the rows of a replay comparison.
          const notice = layer(st, 12, layer(st, 8, s));
          const rows = STATUSES.map((box) => layer(st, 15, layer(box, 5, s)));
          return [notice, ...rows]
            .map((bg) => contrast(fg, bg))
            .filter((x) => x < TEXT)
            .map((x) => `${st}: ${x.toFixed(2)}`);
        }),
      );
      expect(failures).toEqual([]);
    });

    it('draws the trace bars (at 75% opacity) and the p95 line at 3:1 or more', () => {
      const p95 = /const C_P95 = '([^']+)'/.exec(
        readFileSync(join(STYLES, '../components/dashboard/tabs/AnalyticsTab.tsx'), 'utf8'),
      )![1];
      const bars = ['edge-attested-by', 'edge-contains', 'status-success', 'status-failure', 'text-faint'];
      for (const s of surfaces) {
        expect(contrast(parseColour(p95, vars), s), 'p95 line').toBeGreaterThanOrEqual(NON_TEXT);
        for (const b of bars) {
          const [r, g, bl] = parseColour(`var(--color-${b})`, vars);
          expect(contrast(over([r, g, bl, 0.75], s), s), b).toBeGreaterThanOrEqual(NON_TEXT);
        }
      }
    });
  });
});

describe('with the system asking for more contrast', () => {
  const themes = (['dark', 'light'] as const).flatMap((t) => ACCENTS.map((a) => [t, a] as const));

  it.each(themes)('%s %s: every pairing still holds, text reaches 7:1 and dividers 3:1', (theme, accent) => {
    const vars = { ...themeVars(theme, accent), ...block(MORE_CONTRAST, ':root:root') };
    expect(PAIRINGS.filter((p) => ratio(p, vars) < p.min).map((p) => p.role)).toEqual([]);
    for (const s of SURFACES) {
      for (const fg of ['text', 'text-muted', 'text-faint']) {
        expect(ratio({ role: `${fg} on ${s}`, fg, bg: s, min: 7 }, vars), `${fg} on ${s}`).toBeGreaterThanOrEqual(7);
      }
      for (const fg of ['border', 'border-strong', 'border-control']) {
        expect(ratio({ role: `${fg} on ${s}`, fg, bg: s, min: NON_TEXT }, vars), `${fg} on ${s}`).toBeGreaterThanOrEqual(NON_TEXT);
      }
    }
  });
});
