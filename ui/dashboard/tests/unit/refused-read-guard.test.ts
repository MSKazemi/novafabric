/**
 * After a refused refresh (401/403) a view does not keep what an earlier read showed.
 *
 * Read from the parsed sources, no rendering. In every request whose answer is put in React state
 * (`try { … setRows(r.rows) } catch`, `api.x().then(…).catch(…)`), each such state must be replaced
 * or cleared when the request fails: in the failure handler (`if (isRefusal(e)) setRows(null)` is
 * enough), or before the request is sent. A failure that is not a refusal may keep the state and say Stale.
 *
 * Not looked at: a request sent once, in an effect without dependencies (there is no earlier answer),
 * and state whose name says error, loading or busy. KEPT names what was reviewed and holds no answer
 * of an earlier read of the same thing; an entry that is no longer needed must go. What the guard
 * cannot see: data kept in a ref or a module, and a request whose failure is handled in another file.
 */
import { parse } from '@babel/parser';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '../../src');

const RETRY = 'read again only after a failure, so there is no earlier answer';
const ACTION = 'the result of an action, not a read';
const NO_CONTENT = 'a counter, a choice or a position, nothing the server answered';

const KEPT: Record<string, Record<string, string>> = {
  'components/capsule/CapsuleInspector.tsx': { setPickerRuns: RETRY },
  'components/dashboard/ConnectPanel.tsx': { setConnection: 'the credential being tried' },
  'components/dashboard/DashboardApp.tsx': {
    setConnection: 'the credential; a refused one clears it', setServerInfo: 'version and address; signing out clears them',
  },
  'components/dashboard/dashboards/DashboardEditor.tsx': {
    setSaved: ACTION, setText: 'a file the reader chose', setVerdictInput: "the reader's own text",
  },
  'components/dashboard/tabs/ComplianceTab.tsx': { setFetchedRunIds: RETRY, setRunTotal: RETRY },
  'components/dashboard/tabs/DiffTab.tsx': {
    setA: NO_CONTENT, setB: NO_CONTENT, setShownPair: 'the two ids asked for, drawn only with a report',
    setMultiResults: 'the refused run alone loses its comparison (tested)',
  },
  'components/dashboard/tabs/EvalTab.tsx': { setSuites: RETRY },
  'components/dashboard/tabs/HomeTab.tsx': { setCostSummary: RETRY, setSystemHealth: RETRY },
  'components/dashboard/tabs/IncidentsTab.tsx': { setIncomplete: 'says only whether the list was whole; the list is cleared' },
  'components/dashboard/tabs/ReportsTab.tsx': { setChartSpecs: RETRY },
  'components/dashboard/tabs/RunsTab.tsx': {
    setDetailView: NO_CONTENT, setPartialDeletes: ACTION, setReplayResult: ACTION, setSecretsReloadTick: NO_CONTENT,
    setRuns: 'a deleted run leaves the list; useRunSearch reads it', setSelected: NO_CONTENT,
    setValidationStates: 'one entry per run, replaced by the failure',
  },
  'components/dashboard/tabs/SchemaTab.tsx': { setSchema: RETRY },
  'components/dashboard/tabs/admin/ApiKeysPanel.tsx': { setKeys: 'read once, when the panel opens' },
  'components/dashboard/tabs/admin/NewRunIdPanel.tsx': { setRunId: ACTION },
  'components/dashboard/tabs/admin/TokensPanel.tsx': { setResult: 'the one-time token just issued: it must stay' },
  'components/dashboard/tabs/infra/ObjectStoreCard.tsx': { setChainRefused: 'why the chain was not read' },
  'components/dashboard/tabs/kg/LineageAnalysisPanel.tsx': { setRunning: 'the words of a request in progress' },
  'components/dashboard/tabs/registry/useAssetsPage.ts': { setRevision: NO_CONTENT },
  'components/dashboard/tabs/registry/useRegistryActions.ts': { setApprovalsRequired: 'drawn only beside approvals that were read' },
  'components/dashboard/tabs/registry/useSparklineHistory.ts': { setSparklineHistory: 'the refused asset alone loses its trend (tested)' },
  'components/dashboard/tabs/runs/useRunSearch.ts': {
    setAnswered: 'the query asked for', setCostMap: 'drawn only for runs in the list, which is cleared',
  },
  'components/dashboard/tabs/seal/ProposalsPanel.tsx': { setVerifyResult: 'one entry per proposal, replaced by the failure' },
  'components/diff/TimelineView.tsx': { setLoaded: RETRY },
  'components/evidence/EvidenceDetail.tsx': { setDetail: 'an error is drawn in place of the whole view' },
  'components/evidence/EvidenceList.tsx': { setVerifyResults: 'Verify is offered only while there is no result' },
  'components/ui/CommandPalette.tsx': { setFindCommands: 'the command index of the app, not server data' },
};

interface Node { type: string; start: number; [key: string]: unknown }
const isNode = (v: unknown): v is Node => typeof (v as Node | null)?.type === 'string';
const children = (n: Node): Node[] => Object.entries(n)
  .flatMap(([k, v]) => (k === 'loc' || k.endsWith('Comments') ? [] : Array.isArray(v) ? v : [v])).filter(isNode);
const isFunction = (n: Node) => /^(FunctionDeclaration|FunctionExpression|ArrowFunctionExpression)$/.test(n.type);
const nameOf = (n: unknown) => (isNode(n) && n.type === 'Identifier' ? (n.name as string) : null);
const args = (n: Node) => n.arguments as Node[];
/** `x.then(…)` → 'then'. */
const method = (n: Node) => (n.type === 'CallExpression' && (n.callee as Node).type === 'MemberExpression'
  ? nameOf((n.callee as Node).property) : null);
const receiver = (n: Node) => (n.callee as Node).object as Node;

const SETTER = /^set[A-Z]/;
const NO_DATA = /(Error|Err|Errors|Loading|Busy|Pending|Submitting)$/;
const EMPTY = /^(NullLiteral|BooleanLiteral)$/;

function isEmpty(n: Node | undefined): boolean {
  if (!n || EMPTY.test(n.type) || nameOf(n) === 'undefined') return true;
  if (n.type === 'ArrayExpression') return (n.elements as unknown[]).length === 0;
  if (n.type === 'ObjectExpression') return (n.properties as unknown[]).length === 0;
  if (n.type === 'NewExpression') return args(n).length === 0;
  return (n.type === 'StringLiteral' || n.type === 'NumericLiteral') && !n.value;
}

interface Call { name: string; arg: Node | undefined; start: number }

/** The calls in `n`, and those of the functions of this file it calls, `deep` levels down. */
function calls(n: Node, helpers: Map<string, Node>, deep = 2): Call[] {
  const out: Call[] = [];
  const visit = (x: Node) => {
    if (x.type === 'CallExpression') {
      // `refuseRef.current(e)` runs `refuse`: the name a ref to a function has here.
      const ref = method(x) === 'current' ? nameOf(receiver(x))?.replace(/Ref$/, '') : null;
      const name = nameOf(x.callee) ?? ref;
      if (name) {
        out.push({ name, arg: args(x)[0], start: x.start });
        const helper = helpers.get(name);
        if (deep > 0 && helper) out.push(...calls(helper, helpers, deep - 1).map((c) => ({ ...c, start: x.start })));
      }
    }
    children(x).forEach(visit);
  };
  visit(n);
  // `.then(setRows)` hands the answer over without a call.
  const handed = nameOf(n);
  if (handed) out.push({ name: handed, arg: { type: 'Answer', start: n.start }, start: n.start });
  return out.filter((c) => SETTER.test(c.name) && !NO_DATA.test(c.name) && c.name !== 'setTimeout');
}

/** The states of one file that keep an earlier answer when the request fails. */
export function keptStates(source: string): string[] {
  const program = parse(source, { sourceType: 'module', plugins: ['typescript', 'jsx'] }).program as unknown as Node;
  const helpers = new Map<string, Node>();
  const collect = (n: Node) => {
    if (n.type === 'VariableDeclarator' && isNode(n.init) && nameOf(n.id)) {
      const init = n.init.type === 'CallExpression' && nameOf(n.init.callee) === 'useCallback' ? args(n.init)[0] : n.init;
      if (isFunction(init)) helpers.set(nameOf(n.id)!, init);
    }
    children(n).forEach(collect);
  };
  collect(program);

  const kept = new Set<string>();
  const request = (success: Node[], failure: Node[], owner: Node | null) => {
    const start = Math.min(...success.map((s) => s.start));
    const replaced = new Set([
      ...failure.flatMap((f) => calls(f, helpers)),
      ...(owner ? calls(owner, helpers).filter((c) => c.start < start) : []),
    ].filter((c) => !c.arg || !isFunction(c.arg)).map((c) => c.name));
    for (const c of success.flatMap((s) => calls(s, helpers, 0))) {
      if (!isEmpty(c.arg) && !replaced.has(c.name)) kept.add(c.name);
    }
  };

  const visit = (n: Node, owner: Node | null, once: boolean) => {
    if (n.type === 'TryStatement' && isNode(n.handler) && !once && /\bawait\b/.test(source.slice(n.start, n.handler.start))) {
      request([n.block as Node], [n.handler], owner);
    }
    if (n.type === 'CallExpression' && !once) {
      const chain: Node[] = [];
      for (let c = n; method(c); c = receiver(c)) chain.push(c);
      const failure = chain.flatMap((c) => (method(c) === 'catch' ? args(c) : method(c) === 'then' ? args(c).slice(1) : []));
      const success = chain.filter((c) => method(c) === 'then').map((c) => args(c)[0]);
      if (success.length && failure.length) request(success, failure, owner);
    }
    const effect = n.type === 'CallExpression' && nameOf(n.callee) === 'useEffect' && args(n)[1];
    const runsOnce = effect && effect.type === 'ArrayExpression' && (effect.elements as unknown[]).length === 0;
    children(n).forEach((c) => visit(c, isFunction(n) ? n : owner, once || !!runsOnce));
  };
  visit(program, null, false);
  return [...kept].sort();
}

describe('a refused refresh', () => {
  it('keeps no earlier answer in any view', () => {
    const found: Record<string, string[]> = {};
    for (const file of readdirSync(SRC, { recursive: true, encoding: 'utf8' }).sort()) {
      if (!/\.tsx?$/.test(file) || /commands\/(generatedCommands|commandRegistry)\.ts$/.test(file)) continue;
      const source = readFileSync(join(SRC, file), 'utf8');
      if (!/\bcatch\b|\.then\(/.test(source) || !/\bset[A-Z]/.test(source)) continue;
      const kept = keptStates(source);
      if (kept.length) found[file] = kept;
    }
    const reviewed = Object.fromEntries(Object.entries(KEPT).map(([f, s]) => [f, Object.keys(s).sort()]));
    expect(found).toEqual(reviewed);
  }, 60_000);
});

describe('what the guard sees', () => {
  const view = (body: string) => keptStates(`export function V() { const load = useCallback(async () => { ${body} }, []); }`);

  it('rows kept after a failure, with await and with then', () => {
    expect(view('try { const r = await api.x(); setRows(r.rows); } catch (e) { setError(e.message); }')).toEqual(['setRows']);
    expect(view('api.x().then((r) => setRows(r.rows)).catch((e) => setError(e)).finally(() => setLoading(false));')).toEqual(['setRows']);
    expect(view('api.x().then(setRows).catch(setError);')).toEqual(['setRows']);
    expect(view('api.x().then((r) => setRows(r), (e) => setError(e));')).toEqual(['setRows']);
  });

  it('rows cleared on a refusal, before the request, or by a function of the file', () => {
    expect(view('try { setRows(await api.x()); } catch (e) { if (isRefusal(e)) setRows(null); setError(e); }')).toEqual([]);
    expect(view('setRows(null); try { setRows(await api.x()); } catch (e) { setError(e); }')).toEqual([]);
    expect(view('const drop = () => setRows([]); try { setRows(await api.x()); } catch (e) { drop(); }')).toEqual([]);
    expect(view("try { setRead({ state: 'ok', r: await api.x() }); } catch (e) { setRead({ state: 'error' }); }")).toEqual([]);
  });

  it('a function of the file that clears, called before the request or through a ref', () => {
    expect(view('const drop = () => setRows([]); drop(); try { setRows(await api.x()); } catch (e) { setError(e); }')).toEqual([]);
    expect(view('const drop = () => setRows([]); try { setRows(await api.x()); } catch (e) { dropRef.current(e); }')).toEqual([]);
    expect(view('const drop = () => setError(1); drop(); try { setRows(await api.x()); } catch (e) { drop(); }')).toEqual(['setRows']);
  });

  it('an update that keeps the earlier rows clears nothing', () => {
    expect(view('try { setRows(await api.x()); } catch (e) { setRows((rows) => ({ ...rows, stale: true })); }')).toEqual(['setRows']);
  });

  it('a request sent once has no earlier answer', () => {
    expect(keptStates('function V() { useEffect(() => { api.x().then(setRows).catch(setError); }, []); }')).toEqual([]);
    expect(keptStates('function V() { useEffect(() => { api.x().then(setRows).catch(setError); }, [again]); }')).toEqual(['setRows']);
  });
});
