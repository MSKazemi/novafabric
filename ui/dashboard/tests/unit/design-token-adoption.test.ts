/**
 * Token adoption gate for the dashboard (issue #267, second slice).
 *
 * `src/styles/tokens.css` is the single source of truth for colour and type
 * size. This test reads it and the component sources (no rendering, no
 * browser) and fails when a component hardcodes a value the tokens define:
 *
 *   1. Hex colours. A hex literal that equals a colour token's value must be a
 *      reviewed exception (TOKEN_VALUE_EXCEPTIONS, with the reason). Any other
 *      hex literal (a data-visualisation palette, say) is counted per file
 *      (OTHER_HEX_BASELINE). Neither count may grow, and a count that shrank
 *      must be lowered here, so the tables only ever get shorter.
 *   2. Type floor. `--text-2xs` is the smallest size the dashboard uses.
 *      A `text-[Npx]` class or an SVG `fontSize` below it is counted per file
 *      (SUB_FLOOR_BASELINE) and may not grow. Use `text-2xs`.
 *   3. Colours that are not hex. Tailwind palette classes (`bg-teal-500`) and colour
 *      functions or short hex in a string are counted per file the same way.
 *   4. Undeclared tokens. A `var(--color-x)` that tokens.css does not declare paints
 *      nothing, so every one that is used must be declared.
 *
 * Every hex value in any theme or accent block of tokens.css counts as a token
 * value. Contrast of the tokens themselves is gated by design-token-contrast.test.ts.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = join(__dirname, '../..');
const SRC = join(ROOT, 'src');
const TOKENS_CSS = readFileSync(join(SRC, 'styles/tokens.css'), 'utf8');

/** Files whose source the gate reads. Styles are the token files themselves. */
const SOURCE_EXT = /\.(tsx|ts|astro)$/;

/** Hex colour literals in any theme block of tokens.css, lowercased, 6 digits. */
function tokenHexValues(css: string): Set<string> {
  const out = new Set<string>();
  for (const m of css.matchAll(/--color-[a-z0-9-]+:\s*(#[0-9a-fA-F]{6})\b/g)) out.add(m[1].toLowerCase());
  for (const m of css.matchAll(/\[data-accent="[a-z]+"\][^{]*\{([^}]*)\}/g)) {
    for (const h of m[1].matchAll(/--color-[a-z0-9-]+:\s*(#[0-9a-fA-F]{6})\b/g)) out.add(h[1].toLowerCase());
  }
  return out;
}

/** The smallest type token, in px (`--text-2xs`, declared in rem). */
function typeFloorPx(css: string): number {
  const m = css.match(/--text-2xs:\s*([0-9.]+)rem\s*;/);
  if (!m) throw new Error('--text-2xs is not declared in rem in tokens.css');
  return Number(m[1]) * 16;
}

/** Drops block comments and whole-line / trailing `//` comments (not `://`). */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:\w'"`])\/\/[^\n]*/gm, '$1');
}

function hexLiterals(src: string): string[] {
  return [...stripComments(src).matchAll(/#[0-9a-fA-F]{6}\b/g)].map((m) => m[0].toLowerCase());
}

/** Font sizes in px set by a Tailwind `text-[..]` class or an SVG/style `fontSize`. */
function fontSizesPx(src: string): number[] {
  const code = stripComments(src);
  const out: number[] = [];
  for (const m of code.matchAll(/\btext-\[([0-9.]+)(px|rem)\]/g)) {
    out.push(Number(m[1]) * (m[2] === 'rem' ? 16 : 1));
  }
  for (const m of code.matchAll(/\bfontSize(?:=\{|:\s*)([0-9.]+)\b/g)) out.push(Number(m[1]));
  return out;
}

const PALETTE_CLASS =
  /(?<![\w-])(?:text|bg|border|ring|outline|fill|stroke|from|via|to|divide|accent|caret|decoration|shadow|placeholder)-(?:(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}|white|black)(?![\w-])/g;

/** Tailwind classes that name a colour of Tailwind's own palette instead of a token. */
function paletteClasses(src: string): string[] {
  return stripComments(src).match(PALETTE_CLASS) ?? [];
}

/** Colour functions with literal values, and 3, 4 or 8 digit hex that is a whole string or class value. */
function colourFunctions(src: string): string[] {
  return (
    stripComments(src).match(
      /\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(\s*[\d.]|(?<=['"`[])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{3,4})(?=['"`\]])/g,
    ) ?? []
  );
}

function walkAll(dir: string): string[] {
  return readdirSync(dir).map((name) => join(dir, name)).filter((p) => !statSync(p).isDirectory());
}

function countPerFile(find: (src: string) => string[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const f of FILES) {
    const n = find(f.text).length;
    if (n > 0) out[f.path] = n;
  }
  return out;
}

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : SOURCE_EXT.test(name) ? [p] : [];
  });
}

const FILES = walk(SRC)
  .map((p) => ({ path: relative(SRC, p).split('\\').join('/'), text: readFileSync(p, 'utf8') }))
  .sort((a, b) => a.path.localeCompare(b.path));

/**
 * Hex literals equal to a token value that stay hardcoded, and why. A fixed
 * brand or browser-chrome colour cannot follow the theme; a swatch must show a
 * preset whatever the active accent is.
 */
const TOKEN_VALUE_EXCEPTIONS: Record<string, { count: number; reason: string }> = {
  'components/dashboard/AppearancePanel.tsx': {
    count: 12,
    reason: 'accent swatches show each preset, not the active accent; kept equal to tokens.css by the drift test below',
  },
  'components/dashboard/Sidebar.tsx': { count: 3, reason: 'inline brand mark: a fixed palette in either theme' },
  'components/layout/DashboardLayout.astro': { count: 1, reason: '<meta name="theme-color"> cannot use var()' },
  'components/layout/Layout.astro': { count: 1, reason: '<meta name="theme-color"> cannot use var()' },
  'lib/chartExport.ts': { count: 1, reason: 'last-resort PNG background when the computed token is empty' },
};

/** Hex literals that are not a token value: chart palettes, graph node colours. Ratchet only. */
const OTHER_HEX_BASELINE: Record<string, number> = {
  'components/capsule/AgentSwimlane.tsx': 1,
  'components/capsule/ConversationThread.tsx': 1,
  'components/capsule/TraceWaterfall.tsx': 2,
  'components/dashboard/tabs/AnalyticsTab.tsx': 3,
  'components/dashboard/tabs/CostTab.tsx': 1,
  'components/dashboard/ReportChart.tsx': 1,
  'lib/traceUtils.ts': 10,
};

/** Tailwind palette classes. Ratchet only: use a `--color-*` token. */
const PALETTE_BASELINE: Record<string, number> = {
  'components/dashboard/tabs/HomeTab.tsx': 5, // decorative stripes on the journey cards
  'components/dashboard/tabs/registry/ApprovalsDialog.tsx': 1, // this and the next three: modal scrims
  'components/dashboard/tabs/registry/CompareVersionsDialog.tsx': 1,
  'components/dashboard/tabs/registry/SuggestionDraftDialog.tsx': 1,
  'components/ui/CommandPalette.tsx': 1,
  'components/hero/TerminalReplay.tsx': 1, // shadow
};

/** Colour functions and short hex. Ratchet only. */
const COLOUR_FUNCTION_BASELINE: Record<string, number> = {
  'lib/chartExport.ts': 1, // compared with a computed style, never painted
};

/** Font sizes below the `--text-2xs` floor. Ratchet only: migrate to `text-2xs`. */
const SUB_FLOOR_BASELINE: Record<string, number> = {
  "components/capsule/AgentSwimlane.tsx": 8,
  "components/capsule/CapsuleInspector.tsx": 2,
  "components/capsule/ConversationThread.tsx": 10,
  "components/capsule/TraceWaterfall.tsx": 10,
  "components/dashboard/AppearancePanel.tsx": 4,
  "components/dashboard/ReportChart.tsx": 2,
  "components/dashboard/commands/CommandBuilder.tsx": 1,
  "components/dashboard/compliance/GenericExportPanel.tsx": 2,
  "components/dashboard/dashboards/WidgetChart.tsx": 2,
  "components/dashboard/tabs/AnalyticsTab.tsx": 3,
  "components/dashboard/tabs/CaptureTab.tsx": 2,
  "components/dashboard/tabs/CostTab.tsx": 1,
  "components/dashboard/tabs/HomeTab.tsx": 2,
  "components/dashboard/tabs/PolicyTab.tsx": 2,
  "components/dashboard/tabs/ReportsTab.tsx": 2,
  "components/dashboard/tabs/SchemaTab.tsx": 3,
  "components/dashboard/tabs/StorageTab.tsx": 1,
  "components/dashboard/tabs/compliance/AIBOMExportPanel.tsx": 2,
  "components/dashboard/tabs/compliance/AIBOMStatusPanel.tsx": 1,
  "components/dashboard/tabs/compliance/AibomGeneratePanel.tsx": 4,
  "components/dashboard/tabs/compliance/AnnexIVPanel.tsx": 2,
  "components/dashboard/tabs/compliance/AssurancePanel.tsx": 2,
  "components/dashboard/tabs/compliance/AuditCoveragePanel.tsx": 1,
  "components/dashboard/tabs/compliance/AuditPanel.tsx": 3,
  "components/dashboard/tabs/compliance/AuditVerifyPanel.tsx": 1,
  "components/dashboard/tabs/compliance/C2paExportPanel.tsx": 1,
  "components/dashboard/tabs/compliance/ExaminerPanel.tsx": 1,
  "components/dashboard/tabs/compliance/GdprErasurePanel.tsx": 1,
  "components/dashboard/tabs/compliance/HIPAAProofPanel.tsx": 2,
  "components/dashboard/tabs/compliance/NIS2Panel.tsx": 2,
  "components/dashboard/tabs/compliance/NISTRMFExportPanel.tsx": 1,
  "components/dashboard/tabs/compliance/PiiErasePanel.tsx": 3,
  "components/dashboard/tabs/compliance/RoCrateExportPanel.tsx": 1,
  "components/dashboard/tabs/compliance/RoPAExportPanel.tsx": 1,
  "components/dashboard/tabs/compliance/SubjectProofPanel.tsx": 1,
  "components/dashboard/tabs/compliance/ToolPermissionPanel.tsx": 2,
  "components/dashboard/tabs/registry/LifecycleDialogs.tsx": 3,
  "components/dashboard/tabs/runs/EventInspector.tsx": 4,
  "components/diff/TraceDiffGraph.tsx": 4,
  "components/evidence/EvidenceList.tsx": 2,
  "components/ui/Sparkline.tsx": 1,
  "components/ui/TrustRadarGlyph.tsx": 1,
};

describe('design token adoption: hex colours', () => {
  const tokenHex = tokenHexValues(TOKENS_CSS);

  const tokenEqual: Record<string, number> = {};
  const other: Record<string, number> = {};
  for (const f of FILES) {
    for (const h of hexLiterals(f.text)) {
      const bucket = tokenHex.has(h) ? tokenEqual : other;
      bucket[f.path] = (bucket[f.path] ?? 0) + 1;
    }
  }

  it('reads the colour tokens it guards', () => {
    expect(tokenHex.has('#0a0a0c')).toBe(true); // --color-bg
    expect(tokenHex.has('#818cf8')).toBe(true); // --color-accent
    expect(tokenHex.has('#4f46e5')).toBe(true); // light accent
    expect(tokenHex.size).toBeGreaterThan(30);
  });

  it('hardcodes a token value only where it is a reviewed exception', () => {
    const expected = Object.fromEntries(Object.entries(TOKEN_VALUE_EXCEPTIONS).map(([f, e]) => [f, e.count]));
    expect(tokenEqual, 'use var(--color-*) instead, or add a reviewed exception with its reason').toEqual(expected);
  });

  it('keeps the other hex literals at or below their per-file baseline', () => {
    expect(other, 'a new hardcoded colour: use a token, or lower this table when a file is migrated').toEqual(
      OTHER_HEX_BASELINE,
    );
  });

  it('gives every exception a reason', () => {
    for (const [file, e] of Object.entries(TOKEN_VALUE_EXCEPTIONS)) {
      expect(e.reason.length, file).toBeGreaterThan(20);
    }
  });

  it('keeps the accent swatches equal to the accent presets in tokens.css', () => {
    const panel = FILES.find((f) => f.path === 'components/dashboard/AppearancePanel.tsx');
    expect(panel).toBeDefined();
    const presets = [...panel!.text.matchAll(/id:\s*'(\w+)',\s*darkColor:\s*'(#[0-9a-fA-F]{6})',\s*lightColor:\s*'(#[0-9a-fA-F]{6})'/g)];
    expect(presets.map(([, id]) => id)).toEqual(['indigo', 'green', 'violet', 'cyan', 'amber', 'rose']);
    for (const [, id, dark, light] of presets) {
      const darkRule = TOKENS_CSS.match(new RegExp(`^\\[data-accent="${id}"\\]\\s*\\{[^}]*--color-accent:\\s*(#[0-9a-fA-F]{6})`, 'm'));
      const lightRule = TOKENS_CSS.match(
        new RegExp(`^\\[data-theme='light'\\]\\[data-accent="${id}"\\]\\s*\\{[^}]*--color-accent:\\s*(#[0-9a-fA-F]{6})`, 'm'),
      );
      expect(darkRule?.[1].toLowerCase(), `${id} dark swatch`).toBe(dark.toLowerCase());
      expect(lightRule?.[1].toLowerCase(), `${id} light swatch`).toBe(light.toLowerCase());
    }
  });
});

describe('design token adoption: colours that are not hex', () => {
  it('keeps Tailwind palette classes at or below their per-file baseline', () => {
    expect(countPerFile(paletteClasses), 'use a --color-* token, or lower this table when a file is migrated').toEqual(
      PALETTE_BASELINE,
    );
  });

  it('keeps colour functions and short hex at or below their per-file baseline', () => {
    expect(countPerFile(colourFunctions), 'use a --color-* token, or lower this table').toEqual(COLOUR_FUNCTION_BASELINE);
  });

  it('uses only colour tokens that tokens.css declares', () => {
    const declared = new Set([...TOKENS_CSS.matchAll(/(--color-[\w-]+)\s*:/g)].map((m) => m[1]));
    const undeclared = FILES.flatMap((f) =>
      [...stripComments(f.text).matchAll(/var\((--color-[\w-]+)/g)]
        .filter((m) => !declared.has(m[1]))
        .map((m) => `${f.path}: ${m[1]}`),
    );
    expect(undeclared).toEqual([]);
  });
});

describe('design token adoption: type floor', () => {
  const floor = typeFloorPx(TOKENS_CSS);

  const below: Record<string, number> = {};
  for (const f of FILES) {
    const n = fontSizesPx(f.text).filter((px) => px < floor).length;
    if (n > 0) below[f.path] = n;
  }

  it('takes the floor from --text-2xs', () => {
    expect(floor).toBe(10);
  });

  it('keeps sub-floor font sizes at or below their per-file baseline', () => {
    expect(below, 'use text-2xs (or larger); lower this table when a file is migrated').toEqual(SUB_FLOOR_BASELINE);
  });
});

/**
 * A token nothing reads is removed, not kept for later. A token is read by `var(--x)`, by the
 * Tailwind 4 short form `(--x)`, by its name as a string (a `var()` built at run time), or by the
 * utility class Tailwind makes of it (`rounded-md`; a bare `rounded` reads `--radius`).
 */
const UTILITY_PREFIX: Record<string, string> = {
  color: '(?:bg|text|border|ring|outline|fill|stroke|from|via|to|divide|accent|caret|decoration|shadow|placeholder)',
  spacing: '(?:[pm][trblxy]?|gap(?:-[xy])?|space-[xy]|(?:min-|max-)?[wh]|size|top|right|bottom|left|inset(?:-[xy])?)',
  text: 'text',
  radius: 'rounded(?:-[trblse]{1,2})?',
  shadow: 'shadow',
  font: 'font',
  'max-width': 'max-w',
};

/** The colour of a state that no view draws yet. The list only gets shorter. */
const UNREAD_STATE_TOKENS = [
  'loading', 'empty', 'error', 'denied', 'stale', 'not-verified', 'captured', 'unknown', 'proven',
].map((s) => `--color-state-${s}`);

function isRead(token: string, code: string): boolean {
  if (new RegExp(`(?:var)?\\(${token}(?![\\w-])|['"]${token}['"]`).test(code)) return true;
  if (token === '--radius') return /(?<![\w-])rounded(?![\w-])/.test(code);
  const m = token.match(/^--(color|spacing|text|radius|shadow|font|max-width)-(.+)$/);
  if (!m) return false;
  const name = m[2]!.replace('_', '\\.');
  return new RegExp(`(?<![\\w-])-?${UTILITY_PREFIX[m[1]!]}-${name}(?![\\w-])`).test(code);
}

describe('design token adoption: every token has a reader', () => {
  const css = TOKENS_CSS.replace(/\/\*[\s\S]*?\*\//g, '');
  const theme = css.match(/@theme\s*\{([\s\S]*?)\n\}/)?.[1] ?? '';
  const declared = [...theme.matchAll(/^\s*(--[\w-]+)\s*:/gm)].map((m) => m[1]!);
  const styles = walkAll(join(SRC, 'styles')).filter((p) => !p.endsWith('tokens.css'));
  const code = [
    ...FILES.map((f) => stripComments(f.text)),
    ...styles.map((p) => stripComments(readFileSync(p, 'utf8'))),
    ...(css.match(/var\([^)]*\)/g) ?? []),
  ].join('\n');

  it('declares no token that nothing under src reads', () => {
    expect(declared.length).toBeGreaterThan(0);
    expect(declared.filter((t) => !isRead(t, code)).sort()).toEqual([...UNREAD_STATE_TOKENS].sort());
  });

  it('knows the ways a token is read', () => {
    expect(isRead('--color-x', 'a="text-[var(--color-x)]"')).toBe(true);
    expect(isRead('--sidebar-w', 'a="w-(--sidebar-w)"')).toBe(true);
    expect(isRead('--spacing-0_5', 'a="px-0.5"')).toBe(true);
    expect(isRead('--radius-md', 'a="rounded-t-md"')).toBe(true);
    expect(isRead('--sidebar-w', "var(${collapsed ? '--x' : '--sidebar-w'})")).toBe(true);
    expect(isRead('--row-h', 'a="var(--row-height) row-h"')).toBe(false);
  });
});

describe('design token adoption: scanner', () => {
  it('ignores hex in comments, issue numbers and URLs', () => {
    const src = [
      '// fill #c4f0a8',
      '/* stroke #0a0a0c */',
      'const url = "https://example.test/#123456x";',
      'const ok = `issue #268`;',
      "const c = '#10B981'; // trailing #111114",
    ].join('\n');
    expect(hexLiterals(src)).toEqual(['#10b981']);
  });

  it('finds palette classes, colour functions and short hex, and leaves tokens alone', () => {
    const src = [
      'a="hover:bg-teal-500 bg-black/40 text-white to-blue-500" // bg-red-500',
      'b="text-[var(--color-text)] border-current from-scratch text-balance"',
      "c={{ background: 'hsl(220 13% 10%)', color: '#fff', x: 'color-mix(in oklab, var(--color-bg) 5%, transparent)' }}",
      'd="bg-[#ffffff80]" // see #123',
    ].join('\n');
    expect(paletteClasses(src)).toEqual(['bg-teal-500', 'bg-black', 'text-white', 'to-blue-500']);
    expect(colourFunctions(src)).toEqual(['hsl(2', '#fff', '#ffffff80']);
  });

  it('reads tailwind classes, rem sizes and SVG font sizes', () => {
    const src = 'a="text-[9px] text-[0.5rem] text-[11px]" <text fontSize={8}/> {{ fontSize: 7 }} // text-[1px]';
    expect(fontSizesPx(src)).toEqual([9, 8, 11, 8, 7]);
  });

  it('collects token colours from every theme and accent block', () => {
    const css = [
      '@theme { --color-bg: #0A0A0C; --color-x: var(--color-bg); }',
      "[data-theme='light'] { --color-bg: #fbfbfc; }",
      '[data-accent="rose"]  { --color-accent: #f0a8c4; }',
    ].join('\n');
    expect([...tokenHexValues(css)].sort()).toEqual(['#0a0a0c', '#f0a8c4', '#fbfbfc']);
  });
});
