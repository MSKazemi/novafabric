import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { NAV_GROUPS } from '@/components/dashboard/Sidebar';
import {
  compareWithOpenApi, credentialIn, missingViews, SIZES, tabsOf, THEMES, toIndex, type AuditInput, type ViewRecord,
} from '../live/audit-report';

const record = (over: Partial<ViewRecord> = {}): ViewRecord => ({
  view: 'home', width: 1440, theme: 'dark', pictures: ['pictures/home-1440-dark.png'], axe: [], axeIncomplete: [],
  sidewaysPx: 0, problems: [], requests: [], ...over,
});
const input = (over: Partial<AuditInput> = {}): AuditInput => ({
  commit: 'abc', changed: [], date: '2026-01-05T00:00:00Z', facts: {}, views: ['home'], records: [], parity: [],
  failures: [], notCovered: [{ what: 'Firefox', reason: 'one browser' }], openApi: null, performance: 'NOT_RUN: left out.', ...over,
});

describe('dashboard audit report', () => {
  it('reads every tab of the sidebar from its source, so that a new view is in the audit', () => {
    const source = readFileSync(join(__dirname, '../../src/components/dashboard/Sidebar.tsx'), 'utf8');
    expect(tabsOf(source)).toEqual(NAV_GROUPS.flatMap((g) => g.items.map(({ id, label }) => ({ id, label }))));
  });

  it('finds the token, a shortened token and a link with a credential, and nothing in a redacted text', () => {
    const token = ['tok', '9yBbOmL0RhmHgAicnP92THmZU5EM'].join('_');
    expect(credentialIn(`Token: ${token}`, token)).toMatch(/token/);
    expect(credentialIn(`Token: ${token.slice(0, 14)}...`, token)).toMatch(/part/);
    expect(credentialIn('/dashboard?ticket=abcdefgh1234', token)).toMatch(/link/);
    expect(credentialIn('/dashboard?token=<redacted> or `?token=` or ?token=...', token)).toBeNull();
  });

  it('matches requests to the API document, the closest path first', () => {
    const get = { get: {} };
    const doc = { paths: { '/api/runs/{run_id}': get, '/api/runs/search': get, '/api/runs/{run_id}/events': get, '/api/holds': { get: {}, post: {} }, '/api/files/{path}': get } };
    expect(compareWithOpenApi(['GET /api/runs/search', 'GET /api/runs/r1/events', 'GET /api/files/a/b', 'GET /api/gone', 'DELETE /api/holds'], doc)).toEqual({
      undocumented: ['DELETE /api/holds', 'GET /api/gone'],
      readsNotAsked: ['/api/holds', '/api/runs/{run_id}'],
    });
  });

  it('names every missing picture', () => {
    const missing = missingViews(['home'], [record(), record({ width: 390, pictures: [] })]);
    expect(missing).toHaveLength(SIZES.length * THEMES.length - 1);
    expect(missing).toContain('home 390 dark');
    expect(missing).not.toContain('home 1440 dark');
  });

  it('writes findings, a disagreement, what failed and what was not covered', () => {
    const axe = [{ rule: 'color-contrast', impact: 'serious', help: 'Enough | contrast', nodes: 2, example: 'p.a' }];
    const text = toIndex(input({
      changed: ['static/a.js'],
      records: [record({ axe, sidewaysPx: 12, problems: ['HTTP 500 GET /api/x'] }), record({ theme: 'light', axe })],
      parity: [{ check: 'number of runs', said: { dashboard: '3', API: '4' }, same: false }],
      failures: [{ where: 'home 768 dark', error: 'no picture: the page shows the session token' }],
    }));
    expect(text).toContain('with 1 changed file(s): static/a.js');
    expect(text).toContain('Pictures: 2 of 8');
    expect(text).toContain('| color-contrast | serious | Enough \\| contrast | 4 | home (2 pictures) | `p.a` |');
    expect(text).toContain('| home | 1440 | dark | 12 px |');
    expect(text).toContain('| number of runs | dashboard: 3; API: 4 | **no** |');
    expect(text).toContain('HTTP 500 GET /api/x');
    expect(text).toContain('| home 768 dark | no picture: the page shows the session token |');
    expect(text).toContain('- Firefox: one browser');
  });

  it('says NOT_RUN for an empty run and never that nothing was found', () => {
    const text = toIndex(input());
    expect(text).toContain('Pictures: 0 of 8');
    expect(text).toContain('NOT_RUN: the API document was not read.');
    expect(text).toMatch(/## Accessibility[^#]*NOT_RUN/);
    expect(text).toMatch(/## Parity with the real server\n\nNOT_RUN/);
  });
});
