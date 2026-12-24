/**
 * #283 — capability states and CLI parity, fourth slice.
 *
 * Pinned here:
 * - Run actions (replay, dry-run, semantic, exact, redact, delete) are gated on
 *   the route capability whose route the server registers next to theirs
 *   (`runs`): disabled with the reason and the CLI equivalent when it is not
 *   served; unchanged when the server's answer is missing, malformed or older.
 * - `stale`: a readable capability list that a later re-read could not confirm.
 *   The control stays enabled (the server decides) and says why.
 * - The command palette shows the exact CLI equivalent where one exists, and the
 *   run actions' CLI strings resolve against the generated CLI registry.
 * - In-run panels, the backup card and the query panel never call a route the
 *   server does not serve; a refusal reads as a refusal, with a safe alternative.
 * - "About this console" shows the frontend build digest.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// vi.mock is hoisted above the imports, so the class it returns is hoisted with it.
const { ServeApiError } = vi.hoisted(() => ({
  ServeApiError: class ServeApiError extends Error {
    constructor(public status: number, message: string) {
      super(message);
      this.name = 'ServeApiError';
    }
  },
}));

const serverVersion = vi.fn();
const backupStatus = vi.fn();
const getReplayability = vi.fn();
const getRunTrustRadar = vi.fn();
const handlers: Record<string, unknown> = {
  serverVersion: (...a: unknown[]) => serverVersion(...a),
  backupStatus: (...a: unknown[]) => backupStatus(...a),
  getReplayability: (...a: unknown[]) => getReplayability(...a),
  getRunTrustRadar: (...a: unknown[]) => getRunTrustRadar(...a),
};

vi.mock('@/lib/api', () => ({
  // Any call the test does not stub rejects, the way an unmounted route would.
  api: new Proxy(
    {},
    {
      get: (_t, k: string) =>
        handlers[k] ?? (async () => { throw new Error(`not stubbed: ${k}`); }),
    },
  ),
  getConnection: () => ({ token: 'tok', base: 'http://127.0.0.1:4321' }),
  ServeApiError,
}));

import {
  CAPABILITY_LABELS,
  DASHBOARD_API_CONTRACT,
  DASHBOARD_BUILD_DIGEST,
  resetServerVersionCache,
} from '@/lib/versionContract';
import {
  FEATURE_CAPABILITY,
  TAB_CAPABILITY,
  primeCapabilities,
  resetCapabilityStore,
  revalidateCapabilities,
} from '@/lib/featureGate';
import {
  CAPABILITY_STATUSES,
  actionAvailability,
  capabilityStatus,
  readFailureText,
} from '@/lib/capabilityState';
import { useActionAvailability } from '@/components/ui/ActionGateNote';
import { RUN_ACTION_GATE, buildActionMeta, runActionFailureText } from '@/components/dashboard/tabs/runs/actionMeta';
import { CapsuleSummary } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import RunList from '@/components/dashboard/tabs/runs/RunList';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import BackupCard from '@/components/dashboard/tabs/infra/BackupCard';
import ReplayWorkspace from '@/components/replay/ReplayWorkspace';
import TrustRadarPanel from '@/components/dashboard/tabs/seal/TrustRadarPanel';
import { CustomQueryPanel } from '@/components/dashboard/tabs/AnalyticsTab';
import CommandPalette from '@/components/ui/CommandPalette';
import { navPaletteCommands } from '@/components/dashboard/paletteCommands';
import { NAV_GROUPS } from '@/components/dashboard/Sidebar';
import { AboutVersions } from '@/components/dashboard/VersionDiagnostics';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';
import { frontendDigest } from '../../scripts/frontend-digest.mjs';
import type { FullCapsule, RunSummary } from '@/lib/api';
import type { RunAction } from '@/components/dashboard/tabs/runs/types';
import { mkdtempSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const FLAGGED = ['topology', 'topology_live'];
const ALWAYS = Object.keys(CAPABILITY_LABELS).filter((c) => !FLAGGED.includes(c));
const without = (...caps: string[]) => ALWAYS.filter((c) => !caps.includes(c));

function info(over: Record<string, unknown> = {}) {
  return {
    service: 'nova-serve',
    version: '0.110.0',
    build_sha: 'unknown',
    api_contract: DASHBOARD_API_CONTRACT,
    capabilities: [...ALWAYS],
    flag_dependent: FLAGGED,
    ...over,
  };
}

const RUN_ACTIONS: RunAction[] = ['export', 'replay', 'dry-run', 'semantic', 'exact', 'redact', 'delete'];
const run: RunSummary = {
  run_id: 'R1', status: 'error', created_at: '2026-09-20T10:00:00Z', finished_at: null,
  duration_ms: 2500, exit_code: 1, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python', 'agent.py'], novafabric_version: '0.102.1', capsule_path: '/c/R1',
};
const capsule = {
  run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1' }, trace: [],
  model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
} as unknown as FullCapsule;

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  serverVersion.mockReset();
  backupStatus.mockReset();
  getReplayability.mockReset();
  getRunTrustRadar.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

// ---------------------------------------------------------------------------
describe('stale (283.3)', () => {
  it('is part of the vocabulary', () => {
    expect([...CAPABILITY_STATUSES]).toEqual(['supported', 'unsupported', 'not-configured', 'not-permitted', 'denied', 'unknown', 'stale']);
  });

  it('a stale answer is `stale` whatever it said; a refusal still wins', () => {
    expect(capabilityStatus({ state: 'available' }, null, true)).toBe('stale');
    expect(capabilityStatus({ state: 'not-served', serverVersion: null, dashboardVersion: 'unknown' }, null, true)).toBe('stale');
    expect(capabilityStatus({ state: 'available' }, 403, true)).toBe('denied');
    expect(capabilityStatus({ state: 'available' }, null, false)).toBe('supported');
  });

  it('a stale control stays enabled, says why, and keeps the CLI equivalent', () => {
    const gate = { state: 'not-served', serverVersion: '0.100.0', dashboardVersion: '0.113.0' } as const;
    const a = actionAvailability(FEATURE_CAPABILITY.runReplay, gate, null, true);
    expect(a.status).toBe('stale');
    expect(a.enabled).toBe(true);
    expect(a.unavailable).toBeNull();
    expect(a.reason).toMatch(/could not be re-read/);
    expect(a.cli).toBe(FEATURE_CAPABILITY.runReplay.cli);
  });

  function Probe() {
    const a = useActionAvailability(FEATURE_CAPABILITY.runReplay);
    return <p data-testid="status">{a.status}</p>;
  }

  it('a re-read that fails after a readable answer makes it stale; a later readable one clears it', async () => {
    serverVersion.mockResolvedValueOnce(info());
    render(<Probe />);
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('supported'));
    serverVersion.mockRejectedValueOnce(new Error('connection refused'));
    await act(async () => { await revalidateCapabilities(); });
    expect(screen.getByTestId('status')).toHaveTextContent('stale');
    serverVersion.mockResolvedValueOnce(info({ capabilities: without('runs') }));
    await act(async () => { await revalidateCapabilities(); });
    expect(screen.getByTestId('status')).toHaveTextContent('unsupported');
  });

  it('a failed first read is unknown, never stale; the re-read does not start a second chain', async () => {
    serverVersion.mockRejectedValue(new Error('down'));
    render(<Probe />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(1));
    await act(async () => { await revalidateCapabilities(); });
    expect(screen.getByTestId('status')).toHaveTextContent('unknown');
    expect(serverVersion).toHaveBeenCalledTimes(1);
  });

  it('returning to the page re-reads at most once per throttle window', async () => {
    serverVersion.mockResolvedValue(info());
    render(<Probe />);
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('supported'));
    expect(serverVersion).toHaveBeenCalledTimes(1);
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); await Promise.resolve(); });
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(2));
    await act(async () => { window.dispatchEvent(new Event('online')); await Promise.resolve(); });
    expect(serverVersion).toHaveBeenCalledTimes(2);
  });
});

// ---------------------------------------------------------------------------
describe('run action gates (283.2)', () => {
  it('cover every run action; all but export ride on the runs capability', () => {
    expect(Object.keys(RUN_ACTION_GATE).sort()).toEqual([...RUN_ACTIONS].sort());
    expect(RUN_ACTION_GATE.export).toBe(FEATURE_CAPABILITY.runEvidenceExport);
    for (const a of RUN_ACTIONS.filter((x) => x !== 'export')) {
      expect(RUN_ACTION_GATE[a].capability, a).toBe('runs');
      expect(RUN_ACTION_GATE[a].cli, a).toMatch(/^nova /);
    }
  });

  it('run summary: replay buttons are disabled with reason and CLI when runs is not served', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('runs') }));
    const onAction = vi.fn();
    render(<CapsuleSummary run={run} capsule={capsule} onAction={onAction} />);
    const forensic = screen.getByRole('button', { name: 'Forensic replay' });
    const dry = screen.getByRole('button', { name: 'Replay dry-run' });
    await waitFor(() => expect(forensic).toBeDisabled());
    expect(dry).toBeDisabled();
    const note = screen.getByRole('note', { name: 'Forensic replay: not available here' });
    expect(note).toHaveTextContent('"runs" is missing');
    expect(note).toHaveTextContent('nova replay CAPSULE_DIR --mode forensic');
    fireEvent.click(forensic);
    fireEvent.click(dry);
    expect(onAction).not.toHaveBeenCalled();
  });

  // The list is virtualized: give it a viewport so its row renders in jsdom.
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  });
  afterEach(() => vi.restoreAllMocks());

  function renderList(onAction = vi.fn()) {
    const utils = render(
      <RunList
        visibleRuns={[run]} loadedCount={1} totalApprox={1}
        selected={run} onSelect={() => {}} checkedIds={[]} setCheckedIds={() => {}}
        compareA={null} setCompareA={() => {}} costMap={{}} validationStates={{}}
        onValidate={() => {}} onAction={onAction} onShowSecrets={() => {}}
        hasMore={false} loadingMore={false} loadMore={() => {}}
      />,
    );
    return { ...utils, onAction };
  }

  it('run list: every run action is disabled with reason and CLI in its title when runs is not served', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('runs') }));
    const { container, onAction } = renderList();
    await waitFor(() => expect(container.querySelectorAll('[data-index]').length).toBe(1));
    const row = container.querySelector<HTMLElement>('[data-index="0"]')!;
    for (const [label, action] of [
      ['replay', 'replay'], ['dry-run', 'dry-run'], ['semantic', 'semantic'],
      ['exact', 'exact'], ['redact', 'redact'], ['delete', 'delete'],
    ] as const) {
      const b = within(row).getByRole('button', { name: label });
      await waitFor(() => expect(b, label).toBeDisabled());
      expect(b.getAttribute('title'), label).toContain('Not available on this server');
      expect(b.getAttribute('title'), label).toContain(RUN_ACTION_GATE[action].cli!);
      fireEvent.click(b);
    }
    expect(onAction).not.toHaveBeenCalled();
  });

  it.each([
    ['served', () => serverVersion.mockResolvedValue(info())],
    ['no /api/version (404)', () => serverVersion.mockRejectedValue(Object.assign(new Error('nf'), { status: 404 }))],
    ['a failed read', () => serverVersion.mockRejectedValue(new Error('network'))],
    ['capabilities not a list', () => serverVersion.mockResolvedValue(info({ capabilities: 'runs' }))],
    ['capabilities missing', () => serverVersion.mockResolvedValue(info({ capabilities: undefined }))],
    ['a malformed contract', () => serverVersion.mockResolvedValue(info({ api_contract: 'one', capabilities: [] }))],
    ['a body that is not an object', () => serverVersion.mockResolvedValue(null)],
  ])('run list: actions stay enabled when the answer is %s', async (_label, arrange) => {
    arrange();
    const { container } = renderList();
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await waitFor(() => expect(container.querySelectorAll('[data-index]').length).toBe(1));
    const row = container.querySelector<HTMLElement>('[data-index="0"]')!;
    await waitFor(() => expect(within(row).queryByTestId('capability-pending')).toBeNull());
    for (const label of ['replay', 'dry-run', 'semantic', 'exact', 'redact', 'delete']) {
      await waitFor(() => expect(within(row).getByRole('button', { name: label }), label).toBeEnabled());
    }
  });
});

// ---------------------------------------------------------------------------
describe('CLI equivalents (283.5)', () => {
  const generated = new Map(GENERATED_COMMANDS.map((c) => [c.name, c]));

  /** Command path, flags and argument count of one command line, against the registry. */
  function resolve(line: string): { path: string; flags: string[]; problems: string[] } {
    const words = line.split(/\s+/);
    for (let n = words.length; n >= 2; n--) {
      const path = words.slice(0, n).join(' ');
      const def = generated.get(path);
      if (!def) continue;
      const problems: string[] = [];
      const flags = new Map(def.fields.filter((f) => !f.positional).map((f) => [f.flag ?? `--${f.key}`, f]));
      const positionals = def.fields.filter((f) => f.positional).length;
      const used: string[] = [];
      let args = 0;
      const rest = words.slice(n);
      for (let i = 0; i < rest.length; i++) {
        const w = rest[i];
        if (!w.startsWith('-')) { args++; continue; }
        const f = flags.get(w);
        if (!f) { problems.push(`${line}: ${w}`); continue; }
        used.push(w);
        if (f.type !== 'toggle') {
          const v = rest[i + 1];
          if (v === undefined || v.startsWith('-')) problems.push(`${line}: ${w} needs a value`);
          // A literal value must be one the CLI lists for the flag (an enum or a choice).
          else if (f.type === 'select' && !/^[A-Z][A-Z_]*$/.test(v) && !f.options.includes(v)) {
            problems.push(`${line}: ${w} ${v} is not one of ${f.options.filter(Boolean).join('|')}`);
          }
          i++;
        }
      }
      if (args > positionals) problems.push(`${line}: too many arguments`);
      return { path, flags: used.sort(), problems };
    }
    return { path: '', flags: [], problems: [`${line}: no such command`] };
  }

  it('every run action confirmation shows a command the CLI has, with real flags', () => {
    const problems: string[] = [];
    for (const action of RUN_ACTIONS) {
      const meta = buildActionMeta({ run, action })!;
      problems.push(...resolve(meta.cliEquivalent).problems);
    }
    expect(problems).toEqual([]);
  });

  it('the confirmation and the gate name the same command and flags for each action', () => {
    for (const action of RUN_ACTIONS) {
      const meta = resolve(buildActionMeta({ run, action })!.cliEquivalent);
      const gate = resolve(RUN_ACTION_GATE[action].cli!);
      expect(gate.problems, action).toEqual([]);
      expect(meta.path, action).toBe(gate.path);
      expect(meta.flags, action).toEqual(gate.flags);
    }
  });

  it('the registry lists the replay modes, so a wrong mode is caught', () => {
    const mode = generated.get('nova replay')!.fields.find((f) => f.flag === '--mode')!;
    expect(mode.type).toBe('select');
    expect(mode.type === 'select' ? mode.options : []).toEqual(expect.arrayContaining(['mocked', 'forensic', 'semantic', 'exact']));
    expect(resolve('nova replay /c/R1 --mode bogus').problems).toEqual([
      'nova replay /c/R1 --mode bogus: --mode bogus is not one of mocked|forensic|semantic|exact|intervention',
    ]);
  });

  it('the seal-tab panels name a command that reads the capsule, not a run id as a file', () => {
    expect(resolve(FEATURE_CAPABILITY.trustRadar.cli!).problems).toEqual([]);
    expect(resolve(FEATURE_CAPABILITY.redactionXray.cli!).problems).toEqual([]);
    expect(FEATURE_CAPABILITY.trustRadar.cli).toBe('nova trust-radar --capsule CAPSULE_DIR');
    expect(FEATURE_CAPABILITY.redactionXray.cli).toBe('nova redaction-xray --capsule CAPSULE_DIR');
  });

  it('palette entries carry the tab CLI equivalent where one exists, and only there', () => {
    const cmds = navPaletteCommands(NAV_GROUPS, () => {});
    const byId = new Map(cmds.map((c) => [c.id, c]));
    for (const [tab, gate] of Object.entries(TAB_CAPABILITY)) {
      if (!byId.has(`tab:${tab}`)) continue;
      expect(byId.get(`tab:${tab}`)!.cli, tab).toBe(gate.cli);
    }
    expect(byId.get('tab:registry')!.cli).toBe('nova list');
    expect(byId.get('tab:home')!.cli).toBeUndefined();
  });

  it('the palette shows the CLI equivalent beside the entry, and finds it by command', () => {
    // jsdom has no layout: the palette keeps its active row in view.
    Element.prototype.scrollIntoView = vi.fn();
    const run1 = vi.fn();
    render(
      <CommandPalette
        commands={[
          { id: 'tab:registry', label: 'Registry', group: 'Govern', cli: 'nova list', run: run1 },
          { id: 'tab:home', label: 'Home', group: 'Overview', run: () => {} },
        ]}
        onClose={() => {}}
      />,
    );
    const option = screen.getByRole('option', { name: /Registry/ });
    expect(within(option).getByText('nova list')).toBeInTheDocument();
    expect(option).toHaveAccessibleName(/CLI: nova list/);
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'nova list' } });
    expect(screen.getAllByRole('option')[0]).toHaveTextContent('Registry');
  });
});

// ---------------------------------------------------------------------------
describe('reason and safe alternative; refusal is a refusal (283.8)', () => {
  const cli = 'nova redact /c/R1';

  it('a 403 is a refusal with the CLI equivalent, never "not found"', () => {
    const t = runActionFailureText('redact', new ServeApiError(403, 'needs admin'), cli);
    expect(t).toMatch(/refused by the server \(HTTP 403\): needs admin/);
    expect(t).toContain(`CLI equivalent (on the server host): ${cli}`);
    expect(t).not.toMatch(/not (found|available)/i);
  });

  it('a 404 or 501 says not available on this server, with the CLI equivalent', () => {
    for (const status of [404, 501]) {
      const t = runActionFailureText('delete', new ServeApiError(status, 'Not Found'), cli);
      expect(t).toMatch(new RegExp(`not available on this server \\(HTTP ${status}\\)`));
      expect(t).toContain(cli);
      expect(t).not.toMatch(/refused/);
    }
  });

  it('a replay refusal keeps the replay wording and adds the CLI equivalent', () => {
    const t = runActionFailureText('replay', new ServeApiError(403, 'scope'), 'nova replay /c/R1 --mode forensic');
    expect(t).toMatch(/refused by the server \(HTTP 403\)/);
    expect(t).toContain('nova replay /c/R1 --mode forensic');
  });

  it('other failures are failures', () => {
    expect(runActionFailureText('redact', new ServeApiError(500, 'boom'), cli)).toMatch(/^redact failed: boom/);
  });

  it('read failures: refusal, not served, other', () => {
    expect(readFailureText(new ServeApiError(401, 'bad token'))).toBe('Refused by the server (HTTP 401): bad token');
    expect(readFailureText(new ServeApiError(404, 'Not Found'))).toBe('Not available on this server (HTTP 404): Not Found');
    expect(readFailureText(new Error('network'))).toBe('network');
  });
});

// ---------------------------------------------------------------------------
describe('no enabled control calls an unsupported route (283.7)', () => {
  it('backup card: not served → the shared state, and /api/infra/backups is never called', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('backup_status') }));
    render(<BackupCard />);
    await screen.findByRole('note', { name: 'Backup status: not available here' });
    expect(backupStatus).not.toHaveBeenCalled();
  });

  it('backup card: a stale "not served" answer no longer hides the card; the server decides', async () => {
    serverVersion.mockResolvedValueOnce(info({ capabilities: without('backup_status') }));
    backupStatus.mockResolvedValue({ detected: false, reason: 'NOVA_BACKUP_DIR is not set' });
    render(<BackupCard />);
    await screen.findByRole('note', { name: 'Backup status: not available here' });
    serverVersion.mockRejectedValueOnce(new Error('connection refused'));
    await act(async () => { await revalidateCapabilities(); });
    await waitFor(() => expect(backupStatus).toHaveBeenCalled());
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });

  it('backup card: served → read as before', async () => {
    serverVersion.mockResolvedValue(info());
    backupStatus.mockResolvedValue({ detected: false, reason: 'NOVA_BACKUP_DIR is not set' });
    render(<BackupCard />);
    await waitFor(() => expect(backupStatus).toHaveBeenCalled());
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });

  it('query panel: not served → the shared state with the CLI equivalent, no query box', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('query') }));
    render(<CustomQueryPanel />);
    const note = await screen.findByRole('note', { name: 'Query panel: not available here' });
    expect(note).toHaveTextContent('nova query --query-file QUERY_FILE');
    expect(screen.queryByRole('button', { name: /run query/i })).toBeNull();
  });

  it('replay workspace: not served → the shared state, and /replayability is never called', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('replay_workspace') }));
    render(<ReplayWorkspace run={run} capsulePath="/c/R1" onAction={() => {}} load={getReplayability} />);
    await screen.findByRole('note', { name: 'Replay workspace: not available here' });
    expect(getReplayability).not.toHaveBeenCalled();
  });

  it('replay workspace: a 403 reads as a refusal', async () => {
    serverVersion.mockResolvedValue(info());
    getReplayability.mockRejectedValue(new ServeApiError(403, 'needs read'));
    render(<ReplayWorkspace run={run} capsulePath="/c/R1" onAction={() => {}} load={getReplayability} />);
    expect(await screen.findByText(/Refused by the server \(HTTP 403\): needs read/)).toBeInTheDocument();
  });

  it('trust radar: not served → the shared state', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('trust_surfaces') }));
    render(<TrustRadarPanel runIds={['R1']} />);
    await screen.findByRole('note', { name: 'Trust radar: not available here' });
    expect(getRunTrustRadar).not.toHaveBeenCalled();
  });

  it('forensics timeline in the run inspector: not served → the shared state', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('forensics_timeline') }));
    render(
      <RunInspector
        selected={run} capsule={capsule} detailError={null} runs={[run]} isDistributed={false}
        detailView="forensics" setDetailView={() => {}} replayResult={null}
        secretsState={null} childrenState={null} forensicsState={null}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
    await screen.findByRole('note', { name: 'Forensics timeline: not available here' });
  });

  it('forensics timeline: a refusal reads as one', async () => {
    serverVersion.mockResolvedValue(info());
    render(
      <RunInspector
        selected={run} capsule={capsule} detailError={null} runs={[run]} isDistributed={false}
        detailView="forensics" setDetailView={() => {}} replayResult={null}
        secretsState={null} childrenState={null}
        forensicsState={{ runId: 'R1', loading: false, data: null, error: readFailureText(new ServeApiError(403, 'no')) }}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
    expect(await screen.findByText('Refused by the server (HTTP 403): no')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
describe('safe diagnostics: frontend build digest (283.4)', () => {
  it('is defined at build time as a 64-hex sha256', () => {
    expect(DASHBOARD_BUILD_DIGEST).toMatch(/^[0-9a-f]{64}$/);
  });

  it('About this console shows it, shortened, and no credential', async () => {
    serverVersion.mockResolvedValue(info());
    primeCapabilities();
    render(<AboutVersions />);
    const about = await screen.findByTestId('about-versions');
    await waitFor(() => expect(about).toHaveTextContent(`frontend build ${DASHBOARD_BUILD_DIGEST.slice(0, 12)}`));
    expect(about.textContent).not.toContain('tok');
  });

  it('the digest covers the build inputs: stable, order-free, and changed by any edit', () => {
    const root = mkdtempSync(join(tmpdir(), 'digest-'));
    mkdirSync(join(root, 'src', 'lib'), { recursive: true });
    writeFileSync(join(root, 'src', 'lib', 'a.ts'), 'export const a = 1;\n');
    writeFileSync(join(root, 'src', 'b.tsx'), 'export default 2;\n');
    writeFileSync(join(root, 'package-lock.json'), '{}\n');
    const one = frontendDigest(root);
    expect(one).toMatch(/^[0-9a-f]{64}$/);
    expect(frontendDigest(root)).toBe(one);
    writeFileSync(join(root, 'src', 'b.tsx'), 'export default 3;\n');
    expect(frontendDigest(root)).not.toBe(one);
    writeFileSync(join(root, 'src', 'b.tsx'), 'export default 2;\n');
    expect(frontendDigest(root)).toBe(one);
    writeFileSync(join(root, 'src', 'c.ts'), '');
    expect(frontendDigest(root)).not.toBe(one);
  });
});
