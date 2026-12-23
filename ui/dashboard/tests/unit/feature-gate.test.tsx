/**
 * #283 (second slice) — route-capability feature states from `/api/version`.
 *
 * The server's capability list (read off its mounted routes) is the single
 * source for whether a view can be answered. A view whose route is absent shows
 * the shared "not available here" state — why, how to enable it, and the
 * equivalent `nova` command — instead of calling a route that is not there.
 * A server without `/api/version`, or an unreadable answer, changes nothing.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { load } from 'js-yaml';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();
const kgStatus = vi.fn(async () => ({ store: 'kuzu', store_health: 'ok', db_path: '/tmp/kg', edge_count: 0 }));
const handlers: Record<string, unknown> = {
  serverVersion: (...a: unknown[]) => serverVersion(...a),
  kgStatus: (...a: unknown[]) => kgStatus(...(a as [])),
  listRuns: async () => ({ runs: [] }),
  doctor: async () => ({ ok: true, checks: [] }),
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
  ServeApiError: class ServeApiError extends Error {},
}));

import {
  CAPABILITY_LABELS,
  DASHBOARD_API_CONTRACT,
  diagnoseContract,
  loadServerVersion,
  peekServerVersion,
  resetServerVersionCache,
  type VersionProbe,
} from '@/lib/versionContract';
import {
  CAPABILITY_SINCE,
  ENABLE_FLAG,
  FEATURE_CAPABILITY,
  HOLD_MAX_MS,
  TAB_CAPABILITY,
  capabilityState,
  primeCapabilities,
  resetCapabilityStore,
  unavailableProps,
  type GatedFeature,
} from '@/lib/featureGate';
import { resetExtrasCache } from '@/lib/capabilities';
import CapabilityGate, { TabCapabilityGate } from '@/components/ui/CapabilityGate';
import TopologyLauncher, { requestTopology } from '@/components/dashboard/TopologyLauncher';
import KGTab from '@/components/dashboard/tabs/KGTab';
import MaintenanceCard from '@/components/dashboard/tabs/infra/MaintenanceCard';
import { ToastProvider } from '@/lib/ToastContext';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';

const FLAGGED = ['topology', 'topology_live'];
const ALWAYS = Object.keys(CAPABILITY_LABELS).filter((c) => !FLAGGED.includes(c));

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
const ok = (over: Record<string, unknown> = {}): VersionProbe => ({ kind: 'ok', info: info(over) }) as VersionProbe;

class Http404 extends Error {
  status = 404;
}

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  resetExtrasCache();
  serverVersion.mockReset();
  kgStatus.mockClear();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/** A promise the test settles by hand. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** The capability names the server can report, from the generated contract. */
function serverCapabilityNames(): string[] {
  const text = readFileSync(join(__dirname, '../../../../api/openapi-dashboard.yaml'), 'utf8');
  const spec = load(text) as { info: Record<string, unknown> };
  return Object.keys(spec.info['x-nova-capabilities'] as Record<string, unknown>);
}

const without = (...caps: string[]) => ALWAYS.filter((c) => !caps.includes(c));

describe('capabilityState', () => {
  it('a listed capability is available', () => {
    expect(capabilityState(diagnoseContract(ok()), 'alerts')).toEqual({ state: 'available' });
  });

  it('a flag-dependent capability left off is not-enabled, with its flag', () => {
    expect(capabilityState(diagnoseContract(ok()), 'topology')).toEqual({ state: 'not-enabled', flag: '--topology' });
    expect(capabilityState(diagnoseContract(ok()), 'topology_live')).toEqual({ state: 'not-enabled', flag: '--tv5' });
  });

  it('an absent always-served capability is not-served, naming both versions', () => {
    const s = capabilityState(diagnoseContract(ok({ capabilities: without('alerts') }), '1.0', undefined, '0.111.0'), 'alerts');
    expect(s).toEqual({ state: 'not-served', serverVersion: '0.110.0', dashboardVersion: '0.111.0' });
  });

  it('a name newer than the server\'s API contract is unknown, not missing', () => {
    const d = diagnoseContract(ok({ api_contract: '1.0', capabilities: without('alerts') }));
    expect(capabilityState(d, 'alerts', '1.1')).toEqual({ state: 'unknown' });
    expect(capabilityState(d, 'alerts', '2.0')).toEqual({ state: 'unknown' });
    expect(capabilityState(d, 'alerts', '1.0').state).toBe('not-served');
    // A capability with no recorded contract is never called missing.
    expect(capabilityState(d, 'something_new', undefined)).toEqual({ state: 'unknown' });
  });

  it('nothing known yet, an older server without /api/version, or a failed read is unknown', () => {
    expect(capabilityState(null, 'alerts')).toEqual({ state: 'unknown' });
    expect(capabilityState(diagnoseContract({ kind: 'absent' }), 'alerts')).toEqual({ state: 'unknown' });
    expect(capabilityState(diagnoseContract({ kind: 'failed' }), 'alerts')).toEqual({ state: 'unknown' });
    expect(capabilityState(diagnoseContract(ok({ capabilities: 'nope' })), 'alerts')).toEqual({ state: 'unknown' });
  });
});

describe('unavailableProps', () => {
  it('a flag left off names the flag and the full nova serve command', () => {
    const p = unavailableProps(FEATURE_CAPABILITY.liveTopology, { state: 'not-enabled', flag: '--topology' });
    expect(p.reason).toContain('started without --topology');
    expect(p.enable).toBe('nova serve --experimental --topology');
  });

  it('a route the release does not mount names the capability and the upgrade', () => {
    const p = unavailableProps(TAB_CAPABILITY.incidents, {
      state: 'not-served',
      serverVersion: '0.110.0',
      dashboardVersion: '0.111.0',
    });
    expect(p.feature).toBe('Incidents');
    expect(p.reason).toContain('novafabric 0.110.0 does not serve this view');
    expect(p.reason).toContain('"incidents"');
    expect(p.reason).toContain('served by novafabric 0.111.0, the release this dashboard comes from');
    expect(p.enable).toBe("pip install --upgrade 'novafabric>=0.111.0'");
    expect(p.cli).toBe('nova incident list');
  });

  it('an unknown dashboard version never prints a bogus constraint', () => {
    const p = unavailableProps(TAB_CAPABILITY.alerts, { state: 'not-served', serverVersion: null, dashboardVersion: 'unknown' });
    expect(p.enable).toBe('pip install --upgrade novafabric');
    expect(p.reason.startsWith('the server does not serve')).toBe(true);
    expect(p.cli).toBeUndefined();
  });
});

describe('the gate tables match what the server and the CLI really have', () => {
  const gates: GatedFeature[] = [...Object.values(TAB_CAPABILITY), ...Object.values(FEATURE_CAPABILITY)];
  const generated = new Map(GENERATED_COMMANDS.map((c) => [c.name, c]));

  it('every gated capability is one the server can report (generated x-nova-capabilities)', () => {
    const names = serverCapabilityNames();
    for (const g of gates) {
      expect(names).toContain(g.capability);
      expect(Object.keys(CAPABILITY_LABELS)).toContain(g.capability);
    }
  });

  it('every gated capability records the API contract its name appeared in, no newer than this build', () => {
    for (const g of gates) {
      const since = CAPABILITY_SINCE[g.capability];
      expect(since, g.capability).toMatch(/^\d+\.\d+$/);
      const [maj, min] = since.split('.').map(Number);
      const [bMaj, bMin] = DASHBOARD_API_CONTRACT.split('.').map(Number);
      expect(maj < bMaj || (maj === bMaj && min <= bMin), g.capability).toBe(true);
    }
  });

  it('every flag the gate tells people to pass is a real nova serve option', () => {
    const serve = generated.get('nova serve');
    expect(serve).toBeTruthy();
    const flags = new Set(serve!.fields.map((f) => f.flag ?? `--${f.key}`));
    expect(flags.has('--experimental')).toBe(true);
    for (const flag of Object.values(ENABLE_FLAG)) expect(flags.has(flag)).toBe(true);
  });

  it('every CLI equivalent resolves: command path, flags and placeholder count', () => {
    const offenders: string[] = [];
    for (const g of gates) {
      if (!g.cli) continue;
      const words = g.cli.split(/\s+/);
      let matched = false;
      for (let n = words.length; n >= 2 && !matched; n--) {
        const def = generated.get(words.slice(0, n).join(' '));
        if (!def) continue;
        matched = true;
        const rest = words.slice(n);
        const flags = new Map(def.fields.filter((f) => !f.positional).map((f) => [f.flag ?? `--${f.key}`, f]));
        const isPlaceholder = (w: string | undefined) => w !== undefined && /^[A-Z][A-Z_]*$/.test(w);
        const positionals = def.fields.filter((f) => f.positional).length;
        let placeholders = 0;
        for (let i = 0; i < rest.length; i++) {
          const w = rest[i];
          if (!w.startsWith('-')) {
            if (isPlaceholder(w)) placeholders++;
            else offenders.push(`${g.cli}: ${w}`);
            continue;
          }
          const flag = flags.get(w);
          if (!flag) {
            offenders.push(`${g.cli}: ${w}`);
            continue;
          }
          // A flag that takes a value must be followed by an UPPERCASE placeholder for it,
          // or by one of the values the CLI lists for it (`--mode forensic`).
          if (flag.type !== 'toggle') {
            const v = rest[i + 1];
            const listed = v !== undefined && v !== '' && (flag.type === 'select' ? flag.options : []).includes(v);
            if (!isPlaceholder(v) && !listed) offenders.push(`${g.cli}: ${w} needs a VALUE placeholder or a listed value`);
            i++;
          }
        }
        if (placeholders > positionals) offenders.push(`${g.cli}: too many arguments`);
      }
      if (!matched) offenders.push(`${g.cli}: no such command`);
    }
    expect(offenders).toEqual([]);
  });

  it('names the CLI equivalent for the views that have one', () => {
    expect(TAB_CAPABILITY.holds.cli).toBe('nova hold list REGISTRY');
    expect(TAB_CAPABILITY.dashboards.cli).toBe('nova dashboard list');
    expect(TAB_CAPABILITY.registry.cli).toBe('nova list');
    expect(FEATURE_CAPABILITY.knowledgeGraph.cli).toBe('nova kg status');
    // Per-action gates (#283, third slice).
    expect(FEATURE_CAPABILITY.runEvidenceExport.cli).toBe('nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key ~/.novafabric/keys/signing_key.pem');
    expect(FEATURE_CAPABILITY.evidenceCartExport.cli).toBe('nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key ~/.novafabric/keys/signing_key.pem');
    expect(FEATURE_CAPABILITY.savedViews.cli).toBe('nova view save NAME');
  });
});

describe('CapabilityGate', () => {
  const child = <p>the alerts view</p>;

  it('renders the view when the server lists the capability', async () => {
    serverVersion.mockResolvedValue(info());
    render(<CapabilityGate gate={TAB_CAPABILITY.alerts}>{child}</CapabilityGate>);
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    expect(await screen.findByText('the alerts view')).toBeTruthy();
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });

  it('replaces the view with the reason, the fix and the CLI equivalent when the route is absent', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('incidents') }));
    render(
      <CapabilityGate gate={TAB_CAPABILITY.incidents}>
        <p>the incidents view</p>
      </CapabilityGate>,
    );
    const note = await screen.findByTestId('feature-unavailable');
    expect(note.getAttribute('aria-label')).toBe('Incidents: not available here');
    expect(note.textContent).toContain('novafabric 0.110.0 does not serve this view');
    expect(note.textContent).toContain('pip install --upgrade');
    expect(note.textContent).toContain('CLI equivalent:');
    expect(note.textContent).toContain('nova incident list');
    expect(screen.queryByText('the incidents view')).toBeNull();
  });

  it('an older server without /api/version keeps the view (no regression)', async () => {
    serverVersion.mockRejectedValue(new Http404('not found'));
    render(<CapabilityGate gate={TAB_CAPABILITY.alerts}>{child}</CapabilityGate>);
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.getByText('the alerts view')).toBeTruthy();
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });

  it('a failed read keeps the view', async () => {
    serverVersion.mockRejectedValue(new Error('network down'));
    const { unmount } = render(<CapabilityGate gate={TAB_CAPABILITY.alerts}>{child}</CapabilityGate>);
    expect(await screen.findByText('the alerts view')).toBeTruthy();
    unmount(); // cancels the bounded retry
  });

  it('a view mounted before the first read answers makes no call and never flashes', async () => {
    const d = deferred<unknown>();
    serverVersion.mockReturnValue(d.promise);
    const view = vi.fn(() => <p>the incidents view</p>);
    const View = () => view();
    render(
      <CapabilityGate gate={TAB_CAPABILITY.incidents}>
        <View />
      </CapabilityGate>,
    );
    expect(screen.getByTestId('capability-pending').textContent).toContain('Checking what this server serves');
    expect(view).not.toHaveBeenCalled();
    await act(async () => d.resolve(info({ capabilities: without('incidents') })));
    expect(await screen.findByTestId('feature-unavailable')).toBeTruthy();
    expect(view).not.toHaveBeenCalled();
    expect(screen.queryByTestId('capability-pending')).toBeNull();
  });

  it('the wait is bounded: a read that never answers renders the view as before', async () => {
    vi.useFakeTimers();
    serverVersion.mockReturnValue(new Promise(() => {}));
    render(<CapabilityGate gate={TAB_CAPABILITY.alerts}>{child}</CapabilityGate>);
    expect(screen.queryByText('the alerts view')).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HOLD_MAX_MS + 1);
    });
    expect(screen.getByText('the alerts view')).toBeTruthy();
  });

  it('every consumer shares one read and one bounded retry chain', async () => {
    vi.useFakeTimers();
    serverVersion.mockRejectedValue(new Error('network down'));
    render(
      <>
        <CapabilityGate gate={TAB_CAPABILITY.alerts}><p>a</p></CapabilityGate>
        <CapabilityGate gate={TAB_CAPABILITY.incidents}><p>b</p></CapabilityGate>
        <TopologyLauncher />
      </>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(serverVersion).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(serverVersion).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10 * 60_000);
    });
    expect(serverVersion).toHaveBeenCalledTimes(4); // first read + 3 retries, then it stops
  });

  it('priming on connect starts the read before any view mounts', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('alerts') }));
    primeCapabilities();
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(1));
    await act(async () => {});
    render(<CapabilityGate gate={TAB_CAPABILITY.alerts}>{child}</CapabilityGate>);
    expect(screen.getByTestId('feature-unavailable')).toBeTruthy();
    expect(serverVersion).toHaveBeenCalledTimes(1);
  });

  it('starts from an answer already read, so an absent view never renders first', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('alerts') }));
    await loadServerVersion();
    expect(peekServerVersion()?.kind).toBe('ok');
    const view = vi.fn(() => <p>the alerts view</p>);
    const View = () => view();
    render(
      <CapabilityGate gate={TAB_CAPABILITY.alerts}>
        <View />
      </CapabilityGate>,
    );
    expect(screen.getByTestId('feature-unavailable')).toBeTruthy();
    expect(view).not.toHaveBeenCalled();
  });

  it('a tab without a gate entry is never gated', () => {
    render(<TabCapabilityGate gate={undefined}>{child}</TabCapabilityGate>);
    expect(screen.getByText('the alerts view')).toBeTruthy();
    expect(serverVersion).not.toHaveBeenCalled();
  });
});

describe('TopologyLauncher', () => {
  it('opens the page when the server serves topology', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: [...ALWAYS, 'topology', 'topology_live'] }));
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<TopologyLauncher />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Topology/ }).getAttribute('title')).toBe('Open Live Topology view in a new tab'),
    );
    fireEvent.click(screen.getByRole('button', { name: /Topology/ }));
    // Another origin than the page: no token in the URL, and the tab may ask for it.
    expect(open).toHaveBeenCalledWith('http://127.0.0.1:4321/topology/', '_blank');
  });

  it('shows why instead of opening a page that would fail, when started without --topology', async () => {
    serverVersion.mockResolvedValue(info());
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<TopologyLauncher />);
    const button = screen.getByRole('button', { name: /Topology/ });
    await waitFor(() => expect(button.getAttribute('aria-expanded')).toBe('false'));
    fireEvent.click(button);
    expect(open).not.toHaveBeenCalled();
    const note = await screen.findByTestId('feature-unavailable');
    expect(note.textContent).toContain('started without --topology');
    expect(note.textContent).toContain('nova serve --experimental --topology');
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect(button.getAttribute('aria-haspopup')).toBe('dialog');
    // Focus lands on a named dialog whose description is the explanation;
    // Escape returns focus to the launcher.
    const dialog = screen.getByRole('dialog', { name: 'Live topology is not available on this server' });
    expect(document.activeElement).toBe(dialog);
    const described = document.getElementById(dialog.getAttribute('aria-describedby')!);
    expect(described?.textContent).toContain('started without --topology');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it('the command palette request goes through the same check', async () => {
    serverVersion.mockResolvedValue(info());
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<TopologyLauncher />);
    await waitFor(() => expect(screen.getByRole('button', { name: /Topology/ }).getAttribute('aria-expanded')).toBe('false'));
    act(() => requestTopology());
    expect(open).not.toHaveBeenCalled();
    expect(await screen.findByTestId('topology-unavailable')).toBeTruthy();
  });

  it('an older server without /api/version still opens the page', async () => {
    serverVersion.mockRejectedValue(new Http404('not found'));
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<TopologyLauncher />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    fireEvent.click(screen.getByRole('button', { name: /Topology/ }));
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('with no launcher mounted, the palette request opens the page directly', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    requestTopology();
    expect(open).toHaveBeenCalledTimes(1);
  });
});

describe('Maintenance: re-seed topology', () => {
  it('is disabled while the first read is outstanding', () => {
    serverVersion.mockReturnValue(new Promise(() => {}));
    render(
      <ToastProvider>
        <MaintenanceCard />
      </ToastProvider>,
    );
    expect((screen.getByRole('button', { name: /Re-seed topology/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('is disabled, with the reason, when the server was started without --topology', async () => {
    serverVersion.mockResolvedValue(info());
    render(
      <ToastProvider>
        <MaintenanceCard />
      </ToastProvider>,
    );
    const note = await screen.findByTestId('feature-unavailable');
    expect(note.getAttribute('aria-label')).toBe('Re-seed topology: not available here');
    expect((screen.getByRole('button', { name: /Re-seed topology/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('stays enabled on an older server without /api/version', async () => {
    serverVersion.mockRejectedValue(new Http404('not found'));
    render(
      <ToastProvider>
        <MaintenanceCard />
      </ToastProvider>,
    );
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect((screen.getByRole('button', { name: /Re-seed topology/ }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });
});

describe('KG tab', () => {
  it('does not call the KG store when the server does not mount it, and says so', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('knowledge_graph') }));
    await loadServerVersion();
    render(<KGTab />);
    const note = screen.getAllByTestId('feature-unavailable')[0];
    expect(note.getAttribute('aria-label')).toBe('Capsule Knowledge Graph store: not available here');
    expect(note.textContent).toContain('nova kg status');
    expect(kgStatus).not.toHaveBeenCalled();
  });

  it('reads the store as before when the server lists the capability', async () => {
    serverVersion.mockResolvedValue(info());
    render(<KGTab />);
    await waitFor(() => expect(kgStatus).toHaveBeenCalled());
  });

  it('makes no store call while the first read is outstanding', async () => {
    const d = deferred<unknown>();
    serverVersion.mockReturnValue(d.promise);
    render(<KGTab />);
    expect(screen.getByTestId('capability-pending')).toBeTruthy();
    expect(screen.queryByText('Multi-Layer Topology')).toBeNull();
    expect(kgStatus).not.toHaveBeenCalled();
    await act(async () => d.resolve(info()));
    await waitFor(() => expect(kgStatus).toHaveBeenCalled());
  });
});
