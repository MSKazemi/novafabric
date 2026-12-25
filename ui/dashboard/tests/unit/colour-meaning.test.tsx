/**
 * What a colour says in the console: the accent marks position and action, green says that a
 * check passed. Levels, categories and buttons take neither the green nor, for a level, the accent.
 * The values of the tokens are gated in design-token-contrast.test.ts.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import AppearancePanel from '@/components/dashboard/AppearancePanel';
import ForensicsTimelinePanel from '@/components/capsule/ForensicsTimelinePanel';
import { SERIES_COLORS } from '@/components/dashboard/dashboards/model';
import { EU_TIER_CONFIG, NIST_IMPACT_CONFIG } from '@/components/dashboard/tabs/governance/tiers';
import { BADGE_COLOR } from '@/components/dashboard/tabs/infra/badges';
import StateBadge, { DataStateBadge } from '@/components/dashboard/triage/StateBadge';
import TrustRadarGlyph from '@/components/ui/TrustRadarGlyph';

const SRC = join(__dirname, '../../src');
const ACCENT = '--color-accent';
const GREEN = '--color-status-success';

describe('green reports a result', () => {
  it('draws the verified area of the trust radar in the colour of a passed check', () => {
    const { container } = render(
      <TrustRadarGlyph axes={['a', 'b', 'c'].map((key) => ({ key, label: key, value: 1, state: 'ok' as const }))} />,
    );
    const area = [...container.querySelectorAll('polygon')].find((p) => p.getAttribute('fill')?.startsWith('url('));
    expect(area?.getAttribute('stroke')).toBe(`var(${GREEN})`);
    const stops = [...container.querySelectorAll('stop')].map((s) => s.getAttribute('stop-color'));
    expect(stops).toEqual([`var(${GREEN})`, `var(${GREEN})`]);
  });

  it('never colours the hover of a control: a button is an action', () => {
    const files = (readdirSync(SRC, { recursive: true }) as string[]).filter((f) => /\.(tsx?|astro)$/.test(f));
    const green = files.flatMap((f) =>
      [...readFileSync(join(SRC, f), 'utf8').matchAll(/hover:[^\s'"`]*(?:status-success|success-tint)/g)].map((m) => `${f}: ${m[0]}`));
    expect(green).toEqual([]);
  });
});

describe('a level, a category or a state is not a result', () => {
  it('shows an active record and stale data as something to look at, not as selected or failed', () => {
    render(<><StateBadge state="active" /><DataStateBadge state="stale" /></>);
    for (const word of ['active', 'stale']) {
      const cls = screen.getByText(word).className;
      expect(cls, word).toContain('--color-status-pending');
      expect(cls, word).not.toMatch(/accent|failure|success/);
    }
  });

  it('writes the middle risk tier and impact in neutral text, amber stays with "high"', () => {
    for (const cls of [EU_TIER_CONFIG.limited_risk.colorClass, NIST_IMPACT_CONFIG.medium.colorClass]) {
      expect(cls).toContain('text-[var(--color-text-muted)]');
      expect(cls).not.toMatch(/accent|status-/);
    }
    expect(EU_TIER_CONFIG.high_risk.colorClass).toContain('--color-status-pending');
  });

  it('tells "partial UI" from "CLI only" by more than one shade of amber', () => {
    expect(BADGE_COLOR.partial).toContain('text-[var(--color-state-partial)]');
    expect(BADGE_COLOR.placeholder).toContain('text-[var(--color-text-muted)]');
    expect(BADGE_COLOR.placeholder).not.toMatch(/status-|state-/);
    expect(new Set(Object.values(BADGE_COLOR)).size).toBe(4);
  });

  it('draws no event kind of a forensics timeline as a passed check', () => {
    const at = { ts: '2026-01-01T10:00:00Z', source_capsule: 'r', detail: 'd' };
    const { container } = render(
      <ForensicsTimelinePanel loading={false} error={null} data={{
        incident_id: 'i', honesty_line: 'h', source_checks: [], gaps: [],
        events: ['run', 'model-call', 'tool-call'].map((kind, seq) => ({ ...at, seq, kind })),
      }} />,
    );
    expect(container.innerHTML).toContain('--color-edge-attested-by');
    expect(container.innerHTML).not.toContain(GREEN);
  });
});

describe('chart series', () => {
  const css = readFileSync(join(SRC, 'styles/tokens.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  const DARK = css.slice(css.indexOf('@theme'), css.indexOf("[data-theme='light']"));
  const LIGHT = css.slice(css.indexOf("[data-theme='light']"), css.indexOf('@media'));
  const value = (theme: string, token: string): [number, number, number] => {
    const m = new RegExp(`${token}:\\s*#([0-9a-f]{6})`, 'i').exec(theme);
    if (!m) throw new Error(`${token} has no hex value`);
    return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16)) as [number, number, number];
  };
  /** Distance in OKLab, times 100. CSS Color 4 takes 2 as a just noticeable difference. */
  const distance = (a: [number, number, number], b: [number, number, number]) => {
    const lab = (c: number[]) => {
      const [r, g, bl] = c.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
      const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459945 * bl);
      const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * bl);
      const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * bl);
      return [
        0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
      ];
    };
    const [p, q] = [lab(a), lab(b)];
    return 100 * Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
  };
  const tokens = SERIES_COLORS.map((c) => c.replace(/^var\((.+)\)$/, '$1'));

  it('takes no series colour from the accent, which a user can change', () => {
    expect(tokens).not.toContain(ACCENT);
    expect(new Set(tokens).size).toBe(6);
  });

  it.each([['dark', DARK], ['light', LIGHT]])('keeps neighbours apart and off the status colours (%s)', (_, theme) => {
    tokens.forEach((t, i) => {
      const next = tokens[(i + 1) % tokens.length];
      expect(distance(value(theme, t), value(theme, next)), `${t} next to ${next}`).toBeGreaterThan(7);
      for (const st of ['success', 'pending', 'failure']) {
        expect(distance(value(theme, t), value(theme, `--color-status-${st}`)), `${t} and ${st}`).toBeGreaterThan(3);
      }
    });
  });
});

describe('the accent a user chose', () => {
  // jsdom has no matchMedia; the panel asks it for the system theme.
  beforeEach(() => vi.stubGlobal('matchMedia', () => ({ matches: false })));
  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
    document.documentElement.removeAttribute('data-accent');
  });
  const open = () => render(<AppearancePanel sidebarCollapsed={false} triggerRef={{ current: null }} onClose={() => {}} />);
  const pressed = () => screen.getAllByRole('button', { name: /accent$/ })
    .filter((b) => b.getAttribute('aria-pressed') === 'true').map((b) => b.getAttribute('aria-label'));

  it('is indigo until one is chosen', () => {
    open();
    expect(pressed()).toEqual(['Indigo accent']);
  });

  it('stays green when green was saved before, also after a change of the theme', () => {
    localStorage.setItem('novafabric.accent', 'green');
    open();
    expect(pressed()).toEqual(['Green accent']);
    fireEvent.click(screen.getByRole('button', { name: /Dark/ }));
    expect(localStorage.getItem('novafabric.accent')).toBe('green');
    expect(document.documentElement.getAttribute('data-accent')).toBe('green');
  });
});
