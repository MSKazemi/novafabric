/**
 * What the dashboard audit run records, and the index file made from it
 * (dashboard-audit.spec.ts, audit-index.ts). No browser here, so
 * tests/unit/audit-report.test.ts can check it.
 */

export const THEMES = ['dark', 'light'] as const;
export type Theme = (typeof THEMES)[number];

/** The four widths of the audit, each with the height of a usual screen of that kind. */
export const SIZES = [
  { width: 1440, height: 900 },
  { width: 1024, height: 768 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
] as const;

export interface AxeFinding {
  rule: string;
  impact: string;
  help: string;
  nodes: number;
  /** Selector of the first element. */
  example: string;
}

/** One view at one size in one theme. */
export interface ViewRecord {
  view: string;
  width: number;
  theme: Theme;
  /** Picture files, relative to the index. */
  pictures: string[];
  axe: AxeFinding[];
  /** Checks axe could not decide; a person has to. */
  axeIncomplete: string[];
  /** The page itself scrolls sideways by this many CSS pixels. */
  sidewaysPx: number;
  /** Console errors, uncaught errors and answers of 400 and above. */
  problems: string[];
  /** `GET /api/runs/search`: what the page asked the server. */
  requests: string[];
}

export interface ParityRecord {
  check: string;
  /** What each side said, by name: `dashboard`, `API`, `nova ...`. */
  said: Record<string, string>;
  same: boolean;
}

export type Line =
  | { view: ViewRecord }
  | { parity: ParityRecord }
  | { failure: { where: string; error: string } }
  | { notCovered: { what: string; reason: string } }
  | { fact: Record<string, unknown> };

/** `{ id: 'home', label: 'Home', ... }` of the source of lib/tabRegistry.ts, in its order. */
export function tabsOf(registrySource: string): Array<{ id: string; label: string }> {
  return [...registrySource.matchAll(/\{ id: '([a-z]+)', label: '([^']+)'/g)].map((m) => ({ id: m[1], label: m[2] }));
}

/** Pieces of `secret` this long are looked for, so that a shortened one is found too. */
const PIECE = 12;

/** Why `text` must not be shown or stored: it holds a credential of this server. */
export function credentialIn(text: string, secret: string): string | null {
  // Eight characters: `?token=<redacted>` and `?token=...` in a text are no credential.
  if (/[?&](?:token|ticket)=[\w%.~-]{8}/.test(text)) return 'a link with a token or ticket';
  for (let i = 0; i + PIECE <= secret.length; i++) {
    if (text.includes(secret.slice(i, i + PIECE))) return 'the session token, or a part of it';
  }
  return null;
}

/** `/api/runs/{run_id}` as a pattern; `slashes`: its last parameter may hold some, as `{path:path}` does. */
function pathPattern(template: string, slashes: boolean): RegExp {
  const parts = template.split(/\{[^}]+\}/).map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const last = parts.length - 1;
  return new RegExp(`^${parts.map((p, i) => (i === 0 ? p : `${slashes && i === last && p === '' ? '.+' : '[^/]+'}${p}`)).join('')}$`);
}

export interface OpenApi {
  paths: Record<string, Record<string, unknown>>;
}

/** What the pages asked that the server's own API document does not list, and its reads no page asked. */
export function compareWithOpenApi(requests: readonly string[], doc: OpenApi): { undocumented: string[]; readsNotAsked: string[] } {
  const routes = Object.entries(doc.paths).flatMap(([path, methods]) =>
    Object.keys(methods).filter((m) => /^(get|post|put|patch|delete)$/.test(m))
      .map((m) => ({ method: m.toUpperCase(), path, plain: pathPattern(path, false), wide: pathPattern(path, true) })));
  const asked = new Set<(typeof routes)[number]>();
  const undocumented: string[] = [];
  for (const request of [...new Set(requests)].sort()) {
    const [method, path] = request.split(' ');
    const same = routes.filter((r) => r.method === method);
    // The closest match: the document does not say which parameters may hold a slash.
    const route = same.find((r) => r.path === path) ?? same.find((r) => r.plain.test(path)) ?? same.find((r) => r.wide.test(path));
    if (route) asked.add(route);
    else undocumented.push(request);
  }
  return { undocumented, readsNotAsked: routes.filter((r) => r.method === 'GET' && !asked.has(r)).map((r) => r.path).sort() };
}

/** `views` x sizes x themes without a record, so that a missing picture is never silent. */
export function missingViews(views: readonly string[], records: readonly ViewRecord[]): string[] {
  const have = new Set(records.filter((r) => r.pictures.length > 0).map((r) => `${r.view} ${r.width} ${r.theme}`));
  return views.flatMap((v) => SIZES.flatMap((s) => THEMES.map((t) => `${v} ${s.width} ${t}`))).filter((k) => !have.has(k));
}

export interface AuditInput {
  commit: string;
  /** Tracked files that differ from the commit. */
  changed: string[];
  date: string;
  facts: Record<string, unknown>;
  views: string[];
  records: ViewRecord[];
  parity: ParityRecord[];
  failures: Array<{ where: string; error: string }>;
  notCovered: Array<{ what: string; reason: string }>;
  openApi: OpenApi | null;
  /** The performance report's table, or why there is none. */
  performance: string;
}

const cell = (s: string) => s.replace(/\\/g, '\\\\').replace(/\|/g, '\\|').replace(/\s+/g, ' ');
/** `empty` is what no row means: nothing found, or nothing looked at. */
const table = (head: string[], rows: string[][], empty = 'None.') =>
  rows.length === 0 ? [empty] : [`| ${head.join(' | ')} |`, `|${head.map(() => '---').join('|')}|`, ...rows.map((r) => `| ${r.map(cell).join(' | ')} |`)];

/** One line per distinct value of `key`, with where it was seen. */
function grouped<T>(items: readonly T[], key: (t: T) => string): Array<[string, T[]]> {
  const groups = new Map<string, T[]>();
  for (const item of items) groups.set(key(item), [...(groups.get(key(item)) ?? []), item]);
  return [...groups.entries()];
}
const seenIn = (records: readonly ViewRecord[]) =>
  `${[...new Set(records.map((r) => r.view))].join(', ')} (${records.length} pictures)`;

export function toIndex(a: AuditInput): string {
  const missing = missingViews(a.views, a.records);
  const looked = a.records.length > 0 ? 'None.' : 'NOT_RUN: no view was recorded.';
  const cells = a.views.length * SIZES.length * THEMES.length;
  const axe = grouped(a.records.flatMap((r) => r.axe.map((f) => ({ r, f }))), ({ f }) => f.rule);
  const incomplete = grouped(a.records.flatMap((r) => r.axeIncomplete.map((rule) => ({ r, rule }))), ({ rule }) => rule);
  const problems = grouped(a.records.flatMap((r) => r.problems.map((p) => ({ r, p }))), ({ p }) => p);
  const sideways = a.records.filter((r) => r.sidewaysPx > 0);
  const api = a.openApi && compareWithOpenApi(a.records.flatMap((r) => r.requests), a.openApi);
  return [
    '# Dashboard audit evidence',
    '',
    `- Commit: \`${a.commit}\`${a.changed.length > 0 ? ` with ${a.changed.length} changed file(s): ${a.changed.slice(0, 5).join(', ')}${a.changed.length > 5 ? ', ...' : ''}` : ', no changed files'}`,
    `- Date: ${a.date}`,
    ...Object.entries(a.facts).map(([k, v]) => `- ${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`),
    '- Data: made up by the audit script, in a temporary home that was deleted afterwards. No real run.',
    `- Pictures: ${cells - missing.length} of ${cells} (${a.views.length} views, ${SIZES.map((s) => s.width).join(', ')} px, ${THEMES.join(' and ')})`,
    '',
    'This file records what was seen. It is not a pass, and not a claim of conformance.',
    '',
    '## Could not be recorded',
    '',
    ...table(['Where', 'Why'], [...a.failures.map((f) => [f.where, f.error]), ...missing.map((m) => [m, 'no picture'])]),
    '',
    '## Accessibility (axe, no rule turned off)',
    '',
    ...table(['Rule', 'Impact', 'Help', 'Elements', 'Seen in', 'Example'], axe.map(([rule, seen]) => [
      rule, seen[0].f.impact, seen[0].f.help, String(seen.reduce((n, s) => n + s.f.nodes, 0)), seenIn(seen.map((s) => s.r)), `\`${seen[0].f.example}\``,
    ]), looked),
    '',
    `Left to a person (axe could not decide): ${incomplete.length === 0 ? (a.records.length > 0 ? 'nothing' : 'NOT_RUN') : incomplete.map(([rule, seen]) => `${rule} (${seen.length})`).join(', ')}.`,
    '',
    '### Page that scrolls sideways',
    '',
    ...table(['View', 'Width', 'Theme', 'Too wide by'], sideways.map((r) => [r.view, String(r.width), r.theme, `${r.sidewaysPx} px`]), looked),
    '',
    '## Parity with the real server',
    '',
    ...table(['Check', 'Said', 'Same'], a.parity.map((p) => [p.check, Object.entries(p.said).map(([k, v]) => `${k}: ${v}`).join('; '), p.same ? 'yes' : '**no**']), 'NOT_RUN: nothing was compared.'),
    '',
    '### Errors while a view was open',
    '',
    ...table(['Error', 'Seen in'], problems.map(([p, seen]) => [p, seenIn(seen.map((s) => s.r))]), looked),
    '',
    '### Requests against the API document',
    '',
    ...(api
      ? [
          `Asked by a page and not in the server's \`/api/openapi.json\`: ${api.undocumented.length === 0 ? 'none' : api.undocumented.map((u) => `\`${u}\``).join(', ')}.`,
          '',
          `Reads in that document that no view asked when it was opened (${api.readsNotAsked.length}; many need a click or an argument): ${api.readsNotAsked.map((u) => `\`${u}\``).join(', ')}.`,
        ]
      : ['NOT_RUN: the API document was not read.']),
    '',
    '## Speed',
    '',
    a.performance,
    '',
    '## Not covered',
    '',
    ...a.notCovered.map((n) => `- ${n.what}: ${n.reason}`),
    '',
    '## Pictures',
    '',
    'The first picture is what the window shows. "all" is the same view in a window tall enough for its content.',
    '',
    ...table(['View', ...SIZES.flatMap((s) => THEMES.map((t) => `${s.width} ${t}`))], a.views.map((v) => [
      v,
      ...SIZES.flatMap((s) => THEMES.map((t) => {
        const pictures = a.records.find((r) => r.view === v && r.width === s.width && r.theme === t)?.pictures ?? [];
        return pictures.map((p, i) => `[${i === 0 ? 'window' : 'all'}](${p})`).join(' ') || 'missing';
      })),
    ])),
    '',
  ].join('\n');
}
