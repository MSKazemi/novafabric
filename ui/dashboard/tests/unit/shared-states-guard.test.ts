/**
 * A view does not draw its own "failed", "error" or "empty" state.
 *
 * It uses the shared components: `ui/LoadError.tsx` (a read that failed, was refused or is stale),
 * `LoadFailedNotice` in `ui/SuggestionsNotice.tsx` (a side read; the view works without it),
 * `ui/EmptyState.tsx`, `ui/FeatureUnavailable.tsx` (not available on this server) and
 * `ui/PartNotice.tsx` or `ui/TruncationNotice.tsx` (a list shown in part). An action that failed
 * uses `ErrorBox` in `dashboard/helpers.tsx`.
 *
 * Read from the parsed sources, no rendering:
 *   failed  words such as "Could not load", "Failed to load", "Refresh failed" in the view's own text
 *   error   an element in the failure colour, or with role="alert", that holds only a variable
 *           named like an error: `<p role="alert">{error}</p>`
 *   empty   an element whose own text starts with "No …"
 *   part    an element whose own text starts with "Partial" or says "may be partial", or one drawn
 *           on a `truncated`, `complete` or `incomplete` flag
 *
 * NOT_A_STATE lists, per file, the text that looks like a state to this guard and is something else,
 * with the reason. A new state of a view does not belong there. What the guard cannot see: a state in
 * other words, an error in a sentence of its own, a part notice in other words and on another flag, and a
 * "(partial)" added to a line of counts.
 *
 * It also guards the words that docs/developer-guide.md "State names" replaced by a fixed name, in the
 * components, in `src/lib` and in the reasons of the command coverage table (all put words on screen). KEPT
 * counts the places where one of them means something else, per file, with the reason.
 */
import { parse } from '@babel/parser';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

type Kind = 'failed' | 'error' | 'empty' | 'part';
type Counts = Partial<Record<Kind, number>>;

const ROOT = join(__dirname, '../../src/components');
/** The shared components themselves. */
const SHARED = /^(ui\/|dashboard\/helpers\.tsx$)/;
/** Command names and help texts copied from the CLI, no view. */
const GENERATED = /commands\/(generatedCommands|commandRegistry)\.ts$/;

const FAILED = /\b(could not (load|list|refresh)|failed to load|(refresh|reload) failed|diagnostics unavailable)\b/i;
const EMPTY = /^\s*No [a-z]/;
const PARTIAL = /^\s*Partial\b|\b[Mm]ay be partial\b/;
const PART_FLAG = /truncated$|^(in)?complete$/i;
const ERROR_NAME = /(^e|E)rr(or)?$/;
const SHARED_STATE = /^(EmptyState|LoadError|LoadFailedNotice|ErrorBox|FeatureUnavailable|PartNotice|TruncationNotice)$/;

const VERDICT = 'the result of a check or a comparison, not a list without rows';
const HELP = 'a help line or a summary of counts that is always there, not a state that replaces content';
const DATA = 'errors that are part of a result and are listed as data';

const NOT_A_STATE: Record<string, Counts & { reason: string }> = {
  'capsule/WindowedRows.tsx': { empty: 1, reason: 'the live answer of the find field beside the rows, which stay' },
  'dashboard/commands/CoverageView.tsx': { empty: 1, reason: 'the value of one table cell: no reason is recorded' },
  'dashboard/ConnectPanel.tsx': { empty: 1, reason: 'an invitation that opens with a question, not an empty state' },
  'dashboard/tabs/compliance/AibomGeneratePanel.tsx': { error: 1, reason: DATA },
  'dashboard/tabs/EvalTab.tsx': { empty: 1, reason: VERDICT },
  'dashboard/tabs/governance/EvalComparePanel.tsx': { empty: 1, reason: VERDICT },
  'dashboard/tabs/infra/ComponentCards.tsx': { empty: 1, reason: 'a fact about one component in its card' },
  'dashboard/tabs/infra/MCPRiskReportPanel.tsx': { part: 1, reason: VERDICT },
  'dashboard/tabs/infra/MCPScanPanel.tsx': { part: 1, reason: VERDICT },
  'dashboard/tabs/kg/KGIngestAllPanel.tsx': { empty: 1, reason: 'the result of an ingest action, not a list without rows' },
  'dashboard/tabs/lineage/LineageInvestigationBar.tsx': { empty: 1, reason: HELP },
  'dashboard/tabs/OpsTab.tsx': { empty: 1, reason: HELP },
  'dashboard/tabs/registry/CompareVersionsDialog.tsx': { empty: 1, reason: VERDICT },
  'dashboard/tabs/runs/ParityPanels.tsx': { empty: 1, reason: VERDICT },
  'dashboard/tabs/runs/ContentSearchPanel.tsx': { part: 1, reason: 'a note on one row of the results, which is whole itself' },
  'dashboard/tabs/runs/ReplayResultPanes.tsx': { empty: 1, reason: 'the value shown when a score is missing' },
  'dashboard/tabs/runs/RunList.tsx': { error: 1, reason: DATA },
  'dashboard/tabs/seal/SigstoreVerifyPanel.tsx': { error: 1, reason: VERDICT },
  'diff/AlignedDiffView.tsx': { empty: 2, part: 3, reason: VERDICT },
  'diff/MultiAlignedTable.tsx': { part: 1, reason: 'a label in one column head of a comparison' },
  'diff/ContentWordDiff.tsx': { empty: 1, reason: HELP },
  'evidence/EvidenceDetail.tsx': { empty: 1, reason: 'a verification status: nothing has checked a signature' },
};

interface Node { type: string; start: number; end: number; loc: { start: { line: number } }; [key: string]: unknown }
const isNode = (v: unknown): v is Node => typeof (v as Node | null)?.type === 'string';
const childrenOf = (n: Node): Node[] =>
  Object.entries(n).flatMap(([key, v]) => (/^(loc|extra)$|Comments$/.test(key) ? [] : v)).filter(isNode);
const node = (v: unknown) => v as Node;

/** The texts an expression can show: 'a', cond ? 'a' : 'b', x && 'a'. */
function shownTexts(e: Node): string[] {
  switch (e.type) {
    case 'StringLiteral': return [e.value as string];
    case 'TemplateLiteral': return [((e.quasis as Node[])[0]!.value as { cooked: string }).cooked];
    case 'ConditionalExpression': return [...shownTexts(node(e.consequent)), ...shownTexts(node(e.alternate))];
    case 'LogicalExpression': return shownTexts(node(e.right));
    default: return [];
  }
}

/** `error`, `q.error`, `state.loadError!` */
function namesError(e: Node): boolean {
  if (e.type === 'TSNonNullExpression') return namesError(node(e.expression));
  if (e.type === 'Identifier') return ERROR_NAME.test(e.name as string);
  return /^(Optional)?MemberExpression$/.test(e.type) && !e.computed && namesError(node(e.property));
}

/** `page.truncated`, `!scope.complete && ready` */
function readsPartFlag(e: Node): boolean {
  if (e.type === 'Identifier') return PART_FLAG.test(e.name as string);
  return e.type !== 'CallExpression' && childrenOf(e).some(readsPartFlag);
}

/** Parsing every file takes seconds; most hold none of the words the guard looks for. */
const MAY_HOLD_A_STATE = /could not|failed|unavailable|color-status-failure|role="alert"|No [a-z]|partial|truncated|complete/i;

function ownStates(source: string): Record<Kind, string[]> {
  const ast = parse(source, { sourceType: 'module', plugins: ['typescript', 'jsx'] }) as unknown as Node;
  const found: Record<Kind, string[]> = { failed: [], error: [], empty: [], part: [] };
  const add = (kind: Kind, n: Node) => found[kind].push(`line ${n.loc.start.line}`);

  const tagOf = (element: Node) => {
    const name = node(node(element.openingElement).name);
    return source.slice(name.start, name.end);
  };
  /** A plain element, or a file's own `Note`: not a shared component. */
  const drawsItself = (e: Node) => e.type === 'JSXElement' && /^([a-z]|Note$)/.test(tagOf(e));

  const visit = (n: Node, shared: boolean): void => {
    const text = n.type === 'JSXText' || n.type === 'StringLiteral' ? n.value
      : n.type === 'TemplateElement' ? (n.value as { cooked: string }).cooked : '';
    if (FAILED.test((text as string).replace(/\s+/g, ' '))) add('failed', n);

    let inShared = shared;
    if (n.type === 'JSXElement') {
      const opening = node(n.openingElement);
      const tag = tagOf(n);
      inShared ||= SHARED_STATE.test(tag);
      const children = (n.children as Node[]).filter((c) => !(c.type === 'JSXText' && (c.value as string).trim() === ''));
      const [first] = children;
      if (!inShared && drawsItself(n)) {
        const own = children.flatMap((c) => (c.type === 'JSXText' ? [c.value as string]
          : c.type === 'JSXExpressionContainer' ? shownTexts(node(c.expression)) : []));
        if (own.some((t) => PARTIAL.test(t))) add('part', n);
      }
      if (!inShared && /^[a-z]/.test(tag) && first) {
        const inside = first.type === 'JSXExpressionContainer' ? node(first.expression) : null;
        const texts = first.type === 'JSXText' ? [first.value as string] : inside ? shownTexts(inside) : [];
        if (texts.some((t) => EMPTY.test(t))) add('empty', n);
        if (children.length === 1 && inside && namesError(inside)
          && /color-status-failure|role="alert"/.test(source.slice(opening.start, opening.end))) add('error', n);
      }
    }
    if (!inShared && n.type === 'LogicalExpression' && n.operator === '&&'
      && readsPartFlag(node(n.left)) && drawsItself(node(n.right))) add('part', n);
    if (!inShared && n.type === 'ConditionalExpression'
      && readsPartFlag(node(n.test)) && drawsItself(node(n.consequent))) add('part', n);
    childrenOf(n).forEach((c) => visit(c, inShared));
  };
  visit(ast, false);
  return found;
}

const files = (readdirSync(ROOT, { recursive: true }) as string[])
  .map((f) => f.replaceAll('\\', '/'))
  .filter((f) => /\.tsx?$/.test(f) && !SHARED.test(f) && !GENERATED.test(f))
  .sort();

describe('the guard finds a state a view draws itself', () => {
  it.each<[Kind, string]>([
    ['failed', '<p>Could not load the runs: {reason}</p>'],
    ['failed', '<span>Refresh\n failed ({reason}).</span>'],
    ['failed', '<p>{`Failed to load: ${reason}`}</p>'],
    ['error', '<p role="alert">{error}</p>'],
    ['error', '<div className="text-[var(--color-status-failure)]">{state.loadError}</div>'],
    ['empty', '<p>No runs yet.</p>'],
    ['empty', "<li>{filtered ? 'No match.' : 'No runs yet.'}</li>"],
    ['part', '<p>Partial: {reason}.</p>'],
    ['part', '<span>These totals may be partial.</span>'],
    ['part', '<div>{page.truncated && <p>There are more.</p>}</div>'],
    ['part', '<div>{!data.scope.complete && <Note>Some rows are missing.</Note>}</div>'],
    ['part', '<div>{truncated ? <p>There are more.</p> : null}</div>'],
  ])('%s: %s', (kind, jsx) => {
    const found = ownStates(`export const V = () => ${jsx};`);
    expect(found[kind]).toHaveLength(1);
    expect(Object.values(found).flat()).toHaveLength(1);
  });

  it.each([
    '<LoadError what="the runs" error={error} />',
    '<EmptyState message="No runs yet." />',
    '<EmptyState message={<span id="t">No runs yet.</span>} />',
    '<ErrorBox size="compact" message={error} />',
    '<p className="text-[var(--color-status-failure)]">{count}</p>',
    '<p>{total} runs. No more are stored.</p>',
  ])('and not: %s', (jsx) => {
    expect(Object.values(ownStates(`export const V = () => ${jsx};`)).flat()).toEqual([]);
  });
});

describe('views use the shared state components', () => {
  it('draws no state of its own', () => {
    expect(files.length).toBeGreaterThan(150);
    const problems = files.flatMap((f) => {
      const source = readFileSync(join(ROOT, f), 'utf8');
      if (!MAY_HOLD_A_STATE.test(source) && !NOT_A_STATE[f]) return [];
      const found = ownStates(source);
      return (Object.keys(found) as Kind[]).flatMap((kind) => {
        const [now, allowed] = [found[kind].length, NOT_A_STATE[f]?.[kind] ?? 0];
        if (now > allowed) return [`${f}: ${now} own "${kind}" state(s), ${allowed} listed (${found[kind].join(', ')}). Use the shared component.`];
        if (now < allowed) return [`${f}: "${kind}" is down to ${now}. Lower it in NOT_A_STATE.`];
        return [];
      });
    });
    expect(problems, problems.join('\n')).toEqual([]);
  }, 60_000); // it parses about 150 files; the default of 5 s is close on a busy machine

  it('gives every listed text a reason and an existing file', () => {
    for (const [file, listed] of Object.entries(NOT_A_STATE)) {
      expect(listed.reason.length, file).toBeGreaterThan(20);
      expect(files, file).toContain(file);
    }
  });
});

/** The replaced words, each with the name to write. UNVERIFIED in capitals quotes the CLI. */
const REPLACED: Array<[word: string, pattern: RegExp, name: string]> = [
  ['unverified', /\b[Uu]nverified\b/g, 'not verified'],
  ['incomplete', /\b[Ii]ncomplete\b/g, 'partial'],
  ['truncated', /\b[Tt]runcated\b/g, 'partial'],
  ['inferred', /\b[Ii]nferred\b/g, 'derived'],
  ['n/a', /(?<![\w/])[Nn]\/[Aa](?![\w/])/g, 'unknown'],
  // Also in the shared components, where the check for a view's own state does not look.
  ['refresh failed', /\b[Rr]efresh\s+failed\b/g, 'stale'],
  // Only as a label of its own: "recorded" in a sentence says what a run holds.
  ['recorded', /^\s*[Rr]ecorded\s*(?=$|\/)/g, 'captured'],
];

/** The attributes and keys whose text is a label of its own. */
const LABEL_KEY = /^(label|word|source|shown|title)$/;

/** A capture, an erasure or an index that did not finish is not a view that shows a part. */
const UNFINISHED = 'something that did not finish, not a view that shows a part';

const capture = (n: number) => ({ words: { incomplete: n }, reason: `"Capture incomplete": ${UNFINISHED}` });

const KEPT: Record<string, { words: Record<string, number>; reason: string }> = {
  'dashboard/tabs/governance/EuAiActExportPanel.tsx': capture(2),
  'dashboard/tabs/HomeTab.tsx': { words: { incomplete: 7 }, reason: `captures and the runs index: ${UNFINISHED}` },
  'dashboard/tabs/runs/CaptureIncomplete.tsx': capture(1),
  'dashboard/tabs/runs/ExplorerPanels.tsx': capture(1),
  'dashboard/tabs/runs/RunList.tsx': capture(1),
  'dashboard/trust/checks.ts': capture(1),
  '../lib/runEvidence.ts': capture(1),
  '../lib/assureVerdict.ts': { words: { incomplete: 1 }, reason: 'a value of the server report that is compared, not shown' },
  'dashboard/tabs/compliance/PiiErasePanel.tsx': { words: { incomplete: 2 }, reason: `an erasure: ${UNFINISHED}` },
  'ui/NotErasedNotice.tsx': { words: { incomplete: 2 }, reason: `an erasure: ${UNFINISHED}` },
  'dashboard/onboarding/OnboardingPanel.tsx': { words: { incomplete: 1 }, reason: `the runs index: ${UNFINISHED}` },
  'dashboard/tabs/seal/TrustRadarPanel.tsx': {
    words: { 'n/a': 2 },
    reason: 'the Trust Radar axis does not apply to this capsule: "not applicable", not an unknown value',
  },
};

/** `cost-incomplete`, `capture_incomplete`: a test id, a key or a marker, not words on a screen. */
const IDENTIFIER = /^[a-z0-9]+([-_.][a-z0-9]*)+$/i;

/** The literals an expression can show, where it stands as a label. */
function shownNodes(e: Node): Node[] {
  switch (e.type) {
    case 'StringLiteral': return [e];
    case 'TemplateLiteral': return [(e.quasis as Node[])[0]!];
    case 'JSXExpressionContainer': return shownNodes(node(e.expression));
    case 'ConditionalExpression': return [...shownNodes(node(e.consequent)), ...shownNodes(node(e.alternate))];
    case 'LogicalExpression': return shownNodes(node(e.right));
    default: return [];
  }
}

/** The literals under `n` that are a whole label: all an element says, or a `label`-like value. */
function labelsIn(n: Node): Node[] {
  if (n.type === 'JSXElement' || n.type === 'JSXFragment') {
    // Beside other text it is a word of a sentence, not a label.
    const [first, second] = (n.children as Node[]).filter((c) => !(c.type === 'JSXText' && (c.value as string).trim() === ''));
    return first?.type === 'JSXExpressionContainer' && !second ? shownNodes(first) : [];
  }
  if (n.type !== 'JSXAttribute' && n.type !== 'ObjectProperty') return [];
  const key = node(n.type === 'JSXAttribute' ? n.name : n.key);
  return LABEL_KEY.test((key.name ?? key.value) as string) && isNode(n.value) ? shownNodes(n.value) : [];
}

function replacedWords(source: string): Record<string, string[]> {
  const ast = parse(source, { sourceType: 'module', plugins: ['typescript', 'jsx'] }) as unknown as Node;
  const found: Record<string, string[]> = {};
  const labels = new Set<Node>();
  const read = (text: string, n: Node, label: boolean) => {
    if (IDENTIFIER.test(text)) return;
    for (const [word, pattern] of REPLACED) {
      if (word === 'recorded' && !label) continue;
      for (const _ of text.matchAll(pattern)) (found[word] ??= []).push(`line ${n.loc.start.line}`);
    }
  };
  const visit = (n: Node): void => {
    labelsIn(n).forEach((l) => labels.add(l));
    if (n.type === 'JSXText') read(n.value as string, n, true);
    else if (n.type === 'StringLiteral') read(n.value as string, n, labels.has(n));
    else if (n.type === 'TemplateElement') read((n.value as { cooked: string }).cooked, n, labels.has(n));
    childrenOf(n).forEach(visit);
  };
  visit(ast);
  return found;
}

/** The source to read: of the command coverage file, only the reasons, which the table shows. */
function screenSource(file: string, text: string): string {
  if (!file.endsWith('.json')) return text;
  const reasons = Object.values(JSON.parse(text) as Record<string, { reason?: string }>).map((e) => e.reason ?? '');
  return `export default ${JSON.stringify(reasons)};`;
}

describe('the guard finds a replaced state word', () => {
  it('in a reason of the command coverage table, not in a note no screen shows', () => {
    const source = screenSource('commandParity.json', '{"a":{"reason":"Unverified here.","limited":"n/a"}}');
    expect(Object.keys(replacedWords(source))).toEqual(['unverified']);
  });

  it.each([
    ['unverified', '<Badge>unverified</Badge>'],
    ['incomplete', "<p>{`Comparison incomplete: ${why}`}</p>"],
    ['truncated', "<span>{cut ? ' (truncated)' : ''}</span>"],
    ['inferred', '<p>Metadata inferred from the capsule.</p>'],
    ['n/a', "<td>{v ?? 'N/A'}</td>"],
    ['recorded', '<strong>recorded / derived</strong>'],
    ['recorded', '<Field source="recorded" />'],
    ['recorded', '<Badge label="Recorded" />'],
    ['recorded', "<span>{fresh ? 'recorded' : 'derived'}</span>"],
    ['recorded', "<Tags items={[{ word: 'recorded' }]} />"],
    ['refresh failed', '<p>Refresh\n failed ({reason}).</p>'],
  ])('%s: %s', (word, jsx) => {
    expect(Object.keys(replacedWords(`export const V = () => ${jsx};`))).toEqual([word]);
  });

  it.each([
    '<p data-testid="cost-incomplete">{capture_incomplete}</p>',
    '<p>UNVERIFIED; run it in a terminal. Nothing was recorded.</p>',
    "<p>{event.provenance === 'recorded' ? 'not recorded' : 'in /n/a/path'}</p>",
    "<p>No {loaded ? 'loaded' : 'recorded'} parent links it.</p>",
  ])('and not: %s', (jsx) => {
    expect(replacedWords(`export const V = () => ${jsx};`)).toEqual({});
  });
});

describe('views say a state with its fixed name', () => {
  it('uses a replaced word only where KEPT gives the reason', () => {
    const sources = (dir: string) => (readdirSync(join(ROOT, dir), { recursive: true }) as string[])
      .map((f) => join(dir, f).replaceAll('\\', '/'))
      .filter((f) => /\.tsx?$/.test(f) && !GENERATED.test(f) && !f.endsWith('.gen.ts'));
    const all = [...sources(''), ...sources('../lib'), 'dashboard/commands/commandParity.json'].sort();
    expect(all).toContain('../lib/pollFreshness.ts');
    const problems = all.flatMap((f) => {
      const text = readFileSync(join(ROOT, f), 'utf8');
      const source = screenSource(f, text);
      const mayHold = /unverified|incomplete|truncated|inferred|n\/a|recorded|refresh\s+failed/i.test(source);
      if (!mayHold && !KEPT[f]) return [];
      const found = replacedWords(source);
      return REPLACED.flatMap(([word, , name]) => {
        const [now, allowed] = [found[word]?.length ?? 0, KEPT[f]?.words[word] ?? 0];
        if (now > allowed) return [`${f}: "${word}" ${now} time(s), ${allowed} kept (${found[word]!.join(', ')}). Write "${name}".`];
        if (now < allowed) return [`${f}: "${word}" is down to ${now}. Lower it in KEPT.`];
        return [];
      });
    });
    expect(problems, problems.join('\n')).toEqual([]);
  }, 60_000);

  it('gives every kept word a reason and an existing file', () => {
    for (const [file, k] of Object.entries(KEPT)) {
      expect(k.reason.length, file).toBeGreaterThan(20);
      expect(readFileSync(join(ROOT, file), 'utf8').length, file).toBeGreaterThan(0);
    }
  });
});
