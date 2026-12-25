/**
 * A view does not draw its own "failed", "stale" or "empty" state.
 *
 * It uses the shared components: `ui/LoadError.tsx` (a read that failed, was refused or is stale),
 * `LoadFailedNotice` in `ui/SuggestionsNotice.tsx` (a side read; the view works without it) and
 * `ui/EmptyState.tsx`. An action that failed uses `ErrorBox` in `dashboard/helpers.tsx`.
 *
 * Read from the parsed sources, no rendering:
 *   failed  words such as "Could not load", "Failed to load", "Refresh failed" in the view's own text
 *   error   an element in the failure colour, or with role="alert", that holds only a variable
 *           named like an error: `<p role="alert">{error}</p>`
 *   empty   an element whose own text starts with "No …"
 *
 * REMAINING counts what is still there, per file. A count may not grow, and one that shrank must be
 * lowered here, so the list only gets shorter. What the guard cannot see: a state in other words, and
 * an error in a sentence of its own.
 *
 * It also guards the words that docs/developer-guide.md "State names" replaced by a fixed name. KEPT
 * counts the places where one of them means something else, per file, with the reason.
 */
import { parse } from '@babel/parser';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

type Kind = 'failed' | 'error' | 'empty';
type Counts = Partial<Record<Kind, number>>;

const ROOT = join(__dirname, '../../src/components');
/** The shared components themselves. */
const SHARED = /^(ui\/|dashboard\/helpers\.tsx$)/;
/** Command names and help texts copied from the CLI, no view. */
const GENERATED = /commands\/(generatedCommands|commandRegistry)\.ts$/;

const FAILED = /\b(could not (load|list|refresh)|failed to load|(refresh|reload) failed|diagnostics unavailable)\b/i;
const EMPTY = /^\s*No [a-z]/;
const ERROR_NAME = /(^e|E)rr(or)?$/;

const REMAINING: Record<string, Counts> = {
  'capsule/AgentSwimlane.tsx': { empty: 2 },
  'capsule/CapsuleInspector.tsx': { empty: 1 },
  'capsule/ConversationThread.tsx': { empty: 1 },
  'capsule/TraceWaterfall.tsx': { empty: 1 },
  'capsule/WindowedRows.tsx': { empty: 1 },
  'dashboard/commands/CommandBuilder.tsx': { error: 1 },
  'dashboard/commands/CommandList.tsx': { empty: 1 },
  'dashboard/commands/CoverageView.tsx': { empty: 2 },
  'dashboard/compliance/GenericExportPanel.tsx': { error: 2 },
  'dashboard/ConnectPanel.tsx': { empty: 1 },
  'dashboard/CostToolsPanel.tsx': { error: 1 },
  'dashboard/dashboards/DashboardEditor.tsx': { error: 1 },
  'dashboard/dashboards/DashboardsView.tsx': { empty: 1 },
  'dashboard/dashboards/WidgetCard.tsx': { empty: 1 },
  'dashboard/onboarding/OnboardingPanel.tsx': { error: 1 },
  'dashboard/tabs/admin/ApiKeysPanel.tsx': { error: 1 },
  'dashboard/tabs/admin/DatabaseOpsPanel.tsx': { error: 1 },
  'dashboard/tabs/admin/DoctorPanel.tsx': { error: 1 },
  'dashboard/tabs/admin/IngestCapsulePanel.tsx': { error: 1 },
  'dashboard/tabs/admin/NewRunIdPanel.tsx': { error: 1 },
  'dashboard/tabs/admin/RoleManagementPanel.tsx': { error: 2 },
  'dashboard/tabs/admin/TokensPanel.tsx': { error: 2 },
  'dashboard/tabs/AdminTab.tsx': { empty: 1 },
  'dashboard/tabs/AlertsTab.tsx': { empty: 2 },
  'dashboard/tabs/AnalyticsTab.tsx': { empty: 1, error: 2 },
  'dashboard/tabs/compliance/AIBOMExportPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/AibomGeneratePanel.tsx': { error: 2 },
  'dashboard/tabs/compliance/AIBOMStatusPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/AnnexIVPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/AssurancePanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/AuditMapPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/AuditPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/C2paExportPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/ExaminerPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/GdprErasurePanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/HIPAAProofPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/NIS2Panel.tsx': { error: 1 },
  'dashboard/tabs/compliance/NISTRMFExportPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/PiiErasePanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/RoCrateExportPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/RoPAExportPanel.tsx': { error: 1 },
  'dashboard/tabs/compliance/SubjectProofPanel.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/compliance/ToolPermissionPanel.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/CostTab.tsx': { error: 2 },
  'dashboard/tabs/DiffTab.tsx': { failed: 1 },
  'dashboard/tabs/eval/SubmitScoreForm.tsx': { error: 1 },
  'dashboard/tabs/EvalTab.tsx': { empty: 1 },
  'dashboard/tabs/EvidenceTab.tsx': { failed: 1 },
  'dashboard/tabs/governance/ClassifyPanel.tsx': { error: 1 },
  'dashboard/tabs/governance/EuAiActExportPanel.tsx': { error: 1 },
  'dashboard/tabs/governance/EvalComparePanel.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/governance/ManualClassifyPanel.tsx': { error: 1 },
  'dashboard/tabs/governance/VocabulariesPanel.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/HoldsTab.tsx': { empty: 1, error: 2 },
  'dashboard/tabs/HomeTab.tsx': { empty: 1 },
  'dashboard/tabs/infra/BackupCard.tsx': { empty: 1 },
  'dashboard/tabs/infra/CollectorCard.tsx': { empty: 1 },
  'dashboard/tabs/infra/ComponentCards.tsx': { empty: 1 },
  'dashboard/tabs/infra/LineageStoreProfilePanel.tsx': { error: 1 },
  'dashboard/tabs/infra/MCPRiskReportPanel.tsx': { error: 1 },
  'dashboard/tabs/infra/MCPScanPanel.tsx': { error: 1 },
  'dashboard/tabs/infra/StorageOpsCard.tsx': { error: 1 },
  'dashboard/tabs/kg/AgentQueryPanel.tsx': { error: 1 },
  'dashboard/tabs/kg/TopologyLayerPanel.tsx': { error: 1 },
  'dashboard/tabs/lineage/LineageInvestigationBar.tsx': { empty: 1 },
  'dashboard/tabs/lineage/LineageOutline.tsx': { empty: 1 },
  'dashboard/tabs/LineageTab.tsx': { error: 4 },
  'dashboard/tabs/OpsTab.tsx': { empty: 1 },
  'dashboard/tabs/PolicyTab.tsx': { empty: 1, error: 5 },
  'dashboard/tabs/registry/ApprovalsDialog.tsx': { error: 1 },
  'dashboard/tabs/registry/AssetList.tsx': { failed: 1 },
  'dashboard/tabs/registry/CompareVersionsDialog.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/registry/LifecycleDialogs.tsx': { empty: 1, error: 3 },
  'dashboard/tabs/registry/SuggestionsPanels.tsx': { empty: 1 },
  'dashboard/tabs/registry/useRegistryActions.ts': { failed: 2 },
  'dashboard/tabs/ReportsTab.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/RiskTab.tsx': { empty: 1, error: 1 },
  'dashboard/tabs/runs/AggregateStrip.tsx': { empty: 1 },
  'dashboard/tabs/runs/EventInspector.tsx': { empty: 1 },
  'dashboard/tabs/runs/FailurePanels.tsx': { empty: 2 },
  'dashboard/tabs/runs/FilterBar.tsx': { error: 1 },
  'dashboard/tabs/runs/ParityPanels.tsx': { empty: 3, error: 3 },
  'dashboard/tabs/runs/ReplayResultPanes.tsx': { empty: 1 },
  'dashboard/tabs/runs/RunInspector.tsx': { empty: 1, error: 2 },
  'dashboard/tabs/runs/RunList.tsx': { error: 1 },
  'dashboard/tabs/runs/SecretScanPanel.tsx': { empty: 1 },
  'dashboard/tabs/runs/UnloadedRecords.tsx': { failed: 1 },
  'dashboard/tabs/seal/RedactionXrayPanel.tsx': { empty: 2 },
  'dashboard/tabs/seal/SigstoreVerifyPanel.tsx': { error: 1 },
  'dashboard/tabs/SpineTab.tsx': { error: 1 },
  'dashboard/tabs/StorageTab.tsx': { empty: 1 },
  'dashboard/triage/TriagePanel.tsx': { empty: 2, failed: 1 },
  'diff/AlignedDiffView.tsx': { empty: 3 },
  'diff/ContentWordDiff.tsx': { empty: 1 },
  'diff/TraceDiffGraph.tsx': { empty: 1 },
  'evidence/EvidenceDetail.tsx': { empty: 1, error: 1 },
  'evidence/EvidenceList.tsx': { error: 1 },
  'lineage/LineageGraph.tsx': { empty: 2 },
  'registry/RegistryBrowser.tsx': { empty: 2, failed: 1 },
  'replay/ReplayabilityReport.tsx': { empty: 1, failed: 1 },
  'replay/ReplayProvenance.tsx': { empty: 3, failed: 1 },
  'replay/ReplayViewer.tsx': { empty: 2 },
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

/** Parsing every file takes seconds; most hold none of the words the guard looks for. */
const MAY_HOLD_A_STATE = /could not|failed|unavailable|color-status-failure|role="alert"|No [a-z]/i;

function ownStates(source: string): Record<Kind, string[]> {
  const ast = parse(source, { sourceType: 'module', plugins: ['typescript', 'jsx'] }) as unknown as Node;
  const found: Record<Kind, string[]> = { failed: [], error: [], empty: [] };
  const add = (kind: Kind, n: Node) => found[kind].push(`line ${n.loc.start.line}`);

  const visit = (n: Node): void => {
    const text = n.type === 'JSXText' || n.type === 'StringLiteral' ? n.value
      : n.type === 'TemplateElement' ? (n.value as { cooked: string }).cooked : '';
    if (FAILED.test((text as string).replace(/\s+/g, ' '))) add('failed', n);

    if (n.type === 'JSXElement') {
      const opening = node(n.openingElement);
      const tag = source.slice(node(opening.name).start, node(opening.name).end);
      const children = (n.children as Node[]).filter((c) => !(c.type === 'JSXText' && (c.value as string).trim() === ''));
      const [first] = children;
      if (/^[a-z]/.test(tag) && first) {
        const inside = first.type === 'JSXExpressionContainer' ? node(first.expression) : null;
        const texts = first.type === 'JSXText' ? [first.value as string] : inside ? shownTexts(inside) : [];
        if (texts.some((t) => EMPTY.test(t))) add('empty', n);
        if (children.length === 1 && inside && namesError(inside)
          && /color-status-failure|role="alert"/.test(source.slice(opening.start, opening.end))) add('error', n);
      }
    }
    childrenOf(n).forEach(visit);
  };
  visit(ast);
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
  ])('%s: %s', (kind, jsx) => {
    const found = ownStates(`export const V = () => ${jsx};`);
    expect(found[kind]).toHaveLength(1);
    expect(Object.values(found).flat()).toHaveLength(1);
  });

  it.each([
    '<LoadError what="the runs" error={error} />',
    '<EmptyState message="No runs yet." />',
    '<p className="text-[var(--color-status-failure)]">{count}</p>',
    '<p>{total} runs. No more are stored.</p>',
  ])('and not: %s', (jsx) => {
    expect(Object.values(ownStates(`export const V = () => ${jsx};`)).flat()).toEqual([]);
  });
});

describe('views use the shared state components', () => {
  it('draws no state of its own beyond the ones listed as remaining', () => {
    expect(files.length).toBeGreaterThan(150);
    const problems = files.flatMap((f) => {
      const source = readFileSync(join(ROOT, f), 'utf8');
      if (!MAY_HOLD_A_STATE.test(source) && !REMAINING[f]) return [];
      const found = ownStates(source);
      return (Object.keys(found) as Kind[]).flatMap((kind) => {
        const [now, allowed] = [found[kind].length, REMAINING[f]?.[kind] ?? 0];
        if (now > allowed) return [`${f}: ${now} own "${kind}" state(s), ${allowed} allowed (${found[kind].join(', ')}). Use the shared component.`];
        if (now < allowed) return [`${f}: "${kind}" is down to ${now}. Lower it in REMAINING.`];
        return [];
      });
    });
    expect(problems, problems.join('\n')).toEqual([]);
  }, 60_000); // it parses about 150 files; the default of 5 s is close on a busy machine

  it('lists only files that exist', () => {
    expect(Object.keys(REMAINING).filter((f) => !files.includes(f))).toEqual([]);
  });
});

/** The replaced words, each with the name to write. UNVERIFIED in capitals quotes the CLI. */
const REPLACED: Array<[word: string, pattern: RegExp, name: string]> = [
  ['unverified', /\b[Uu]nverified\b/g, 'not verified'],
  ['incomplete', /\b[Ii]ncomplete\b/g, 'partial'],
  ['truncated', /\b[Tt]runcated\b/g, 'partial'],
  ['inferred', /\b[Ii]nferred\b/g, 'derived'],
  ['n/a', /(?<![\w/])[Nn]\/[Aa](?![\w/])/g, 'unknown'],
  // Only as a label of its own: "recorded" in a sentence says what a run holds.
  ['recorded', /^\s*recorded\s*(?=$|\/)/g, 'captured'],
];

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

function replacedWords(source: string): Record<string, string[]> {
  const ast = parse(source, { sourceType: 'module', plugins: ['typescript', 'jsx'] }) as unknown as Node;
  const found: Record<string, string[]> = {};
  const read = (text: string, n: Node, label: boolean) => {
    if (IDENTIFIER.test(text)) return;
    for (const [word, pattern] of REPLACED) {
      if (word === 'recorded' && !label) continue;
      for (const _ of text.matchAll(pattern)) (found[word] ??= []).push(`line ${n.loc.start.line}`);
    }
  };
  const visit = (n: Node): void => {
    if (n.type === 'JSXText') read(n.value as string, n, true);
    else if (n.type === 'StringLiteral') read(n.value as string, n, false);
    else if (n.type === 'TemplateElement') read((n.value as { cooked: string }).cooked, n, false);
    else if (n.type === 'JSXAttribute' && node(n.name).name === 'source' && isNode(n.value)) {
      const v = n.value as Node;
      if (v.type === 'StringLiteral') read(v.value as string, v, true);
    }
    childrenOf(n).forEach(visit);
  };
  visit(ast);
  return found;
}

describe('the guard finds a replaced state word', () => {
  it.each([
    ['unverified', '<Badge>unverified</Badge>'],
    ['incomplete', "<p>{`Comparison incomplete: ${why}`}</p>"],
    ['truncated', "<span>{cut ? ' (truncated)' : ''}</span>"],
    ['inferred', '<p>Metadata inferred from the capsule.</p>'],
    ['n/a', "<td>{v ?? 'N/A'}</td>"],
    ['recorded', '<strong>recorded / derived</strong>'],
    ['recorded', '<Field source="recorded" />'],
  ])('%s: %s', (word, jsx) => {
    expect(Object.keys(replacedWords(`export const V = () => ${jsx};`))).toEqual([word]);
  });

  it.each([
    '<p data-testid="cost-incomplete">{capture_incomplete}</p>',
    '<p>UNVERIFIED; run it in a terminal. Nothing was recorded.</p>',
    "<p>{event.provenance === 'recorded' ? 'not recorded' : 'in /n/a/path'}</p>",
  ])('and not: %s', (jsx) => {
    expect(replacedWords(`export const V = () => ${jsx};`)).toEqual({});
  });
});

describe('views say a state with its fixed name', () => {
  it('uses a replaced word only where KEPT gives the reason', () => {
    const all = (readdirSync(ROOT, { recursive: true }) as string[])
      .map((f) => f.replaceAll('\\', '/'))
      .filter((f) => /\.tsx?$/.test(f) && !GENERATED.test(f))
      .sort();
    const problems = all.flatMap((f) => {
      const source = readFileSync(join(ROOT, f), 'utf8');
      const mayHold = /unverified|incomplete|truncated|inferred|n\/a|recorded/i.test(source);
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
