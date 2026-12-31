/**
 * #263 / #283 — version identity and API-contract diagnostics.
 *
 * The server reports its release, API contract and served capabilities in
 * `GET /api/version`; the dashboard compares them with what it was built for.
 * A difference becomes a non-blocking notice that says what differs, what
 * still works and what to upgrade. Anything unreadable says nothing.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { load } from 'js-yaml';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();

vi.mock('@/lib/api', () => ({
  api: { serverVersion: (...a: unknown[]) => serverVersion(...a) },
  getConnection: () => ({ token: 'tok', base: 'http://127.0.0.1:4321' }),
}));

import {
  CAPABILITY_LABELS,
  CAPABILITY_SINCE,
  DASHBOARD_API_CONTRACT,
  FLAG_HINTS,
  capabilityLabel,
  diagnoseContract,
  parseContract,
  resetServerVersionCache,
  shouldNotify,
  type VersionProbe,
} from '@/lib/versionContract';
import { AboutVersions, VersionNotice, explain } from '@/components/dashboard/VersionDiagnostics';
import { capabilityState } from '@/lib/featureGate';
import KeyboardHelp from '@/components/ui/KeyboardHelp';

const ALL = Object.keys(CAPABILITY_LABELS);
const FLAGGED = Object.keys(FLAG_HINTS);
const ALWAYS = ALL.filter((c) => !FLAGGED.includes(c));

function info(over: Record<string, unknown> = {}) {
  return {
    service: 'nova-serve',
    version: '0.109.0',
    build_sha: 'a39dc00dd13a65bfcda8341963df8b173a0a6ae9',
    api_contract: DASHBOARD_API_CONTRACT,
    capabilities: [...ALWAYS],
    flag_dependent: FLAGGED,
    ...over,
  };
}
const ok = (over: Record<string, unknown> = {}): VersionProbe =>
  ({ kind: 'ok', info: info(over) }) as VersionProbe;

/** The generated dashboard contract, read from the real file. */
function generatedInfo(): Record<string, unknown> {
  const text = readFileSync(join(__dirname, '../../../../api/openapi-dashboard.yaml'), 'utf8');
  const spec = load(text) as { info: Record<string, unknown> };
  return spec.info;
}

/** The upload checks named by contract 1.10, after v0.124.0 (contract 1.9). */
const ADDED_IN_1_10 = [
  'console_read_assure_baseline_verify',
  'console_read_eval_suite_chain_verify',
  'console_read_safety_case_verify',
  'console_read_evidence_runai_verify',
];
/** Whether a 1.7 server has no name for the capability. */
const newerThan17 = (c: string) => ['1.9', '1.10', '1.11'].includes(CAPABILITY_SINCE[c] ?? '');

class Http404 extends Error {
  status = 404;
}

beforeEach(() => {
  resetServerVersionCache();
  serverVersion.mockReset();
  try { sessionStorage.clear(); } catch { /* ignore */ }
});
afterEach(() => resetServerVersionCache());

describe('the dashboard is built for the generated contract', () => {
  it('DASHBOARD_API_CONTRACT equals info.x-nova-api-contract', () => {
    expect(generatedInfo()['x-nova-api-contract']).toBe(DASHBOARD_API_CONTRACT);
  });

  it('knows exactly the capabilities the server can report', () => {
    // Both directions: a name the server cannot report would always read as
    // "not served"; a server name the dashboard lacks would make a matching
    // pair look "newer".
    const server = Object.keys(generatedInfo()['x-nova-capabilities'] as Record<string, string>).sort();
    expect([...ALL].sort()).toEqual(server);
  });

  it('records for every capability the contract its name appeared in', () => {
    // Without an entry, a server that predates the name would be said to lack the feature.
    expect(Object.keys(CAPABILITY_SINCE).sort()).toEqual([...ALL].sort());
  });

  it('every flag hint names a known capability', () => {
    for (const k of Object.keys(FLAG_HINTS)) expect(ALL).toContain(k);
  });
});

describe('parseContract', () => {
  it('accepts MAJOR.MINOR only', () => {
    expect(parseContract('1.0')).toEqual({ major: 1, minor: 0 });
    expect(parseContract('12.3')).toEqual({ major: 12, minor: 3 });
    expect(parseContract('1')).toBeNull();
    expect(parseContract('1.0.0')).toBeNull();
    expect(parseContract(1)).toBeNull();
    expect(parseContract(undefined)).toBeNull();
  });
});

describe('diagnoseContract', () => {
  it('a matching server is compatible and gets no notice', () => {
    const d = diagnoseContract(ok());
    expect(d.status).toBe('compatible');
    expect(d.missing).toEqual([]);
    expect(shouldNotify(d)).toBe(false);
  });

  it('a flag left off is configuration, not a version difference', () => {
    const d = diagnoseContract(ok());
    expect(d.notEnabled.sort()).toEqual([...FLAGGED].sort());
    expect(d.status).toBe('compatible');
  });

  it('a server started with --console-read is not a newer one', () => {
    const reads = ALL.filter((c) => c.startsWith('console_read_'));
    expect(reads).toHaveLength(81);
    const d = diagnoseContract(ok({ capabilities: [...ALWAYS, ...reads] }));
    expect(d.unknownToDashboard).toEqual([]);
    expect(d.status).toBe('compatible');
    expect(shouldNotify(d)).toBe(false);
  });

  it('a missing capability makes the server older and names it', () => {
    const d = diagnoseContract(ok({ capabilities: ALWAYS.filter((c) => c !== 'replay_workspace') }));
    expect(d.status).toBe('server-older');
    expect(d.missing).toEqual(['replay_workspace']);
    expect(shouldNotify(d)).toBe(true);
  });

  it('a lower minor contract is older even with every capability', () => {
    expect(diagnoseContract(ok({ api_contract: '1.0' }), '1.1').status).toBe('server-older');
  });

  it('a server that predates a capability name is not said to lack it', () => {
    // What novafabric 0.122.0 (contract 1.7) reports: it has no name for what
    // contracts 1.9, 1.10 and 1.11 named, though it serves some of those routes.
    const named = ALWAYS.filter((c) => !newerThan17(c));
    const old = { api_contract: '1.7', flag_dependent: ['topology', 'topology_live'] };
    const d = diagnoseContract(ok({ ...old, capabilities: named }));
    expect(d.status).toBe('server-older');
    expect(d.missing).toEqual([]);
    expect(d.unreported).toEqual(ALL.filter(newerThan17));
    expect(d.unreported).toHaveLength(87);
    // A name its contract does know is still missing.
    const less = diagnoseContract(ok({ ...old, capabilities: named.filter((c) => c !== 'holds') }));
    expect(less.missing).toEqual(['holds']);
    // And a server of this contract cannot be excused.
    expect(diagnoseContract(ok({ capabilities: named })).missing).toHaveLength(6);
  });

  it('a server from before contract 1.9 has no console read, whatever it can name', () => {
    // The first release that mounts one speaks contract 1.9. Asking an older server
    // anyway was answered with HTTP 405 when the eval view opened.
    const named = ALWAYS.filter((c) => !newerThan17(c));
    const flags = ['topology', 'topology_live'];
    const d = diagnoseContract(ok({ api_contract: '1.7', flag_dependent: flags, capabilities: named }));
    for (const c of ['console_read_eval_score_config_list', 'console_read_trust_path_verify']) {
      expect(capabilityState(d, c).state, c).toBe('not-served');
    }
    // A write named in contract 1.9 is older than its name: still offered.
    expect(capabilityState(d, 'admin_tokens').state).toBe('unknown');
    const { works } = explain(d);
    expect(works).toContain('It has no console read operations');
    expect(works).not.toContain(capabilityLabel('console_read_eval_score_config_list'));
    expect(works).toContain(capabilityLabel('admin_tokens'));
    // A 1.9 server cannot name the 1.11 check, and may serve it.
    const later = diagnoseContract(ok({ api_contract: '1.9', flag_dependent: flags }));
    expect(capabilityState(later, 'console_read_trust_path_verify').state).toBe('unknown');
  });

  it('a v0.124.0 server is not said to lack the checks named in contract 1.10', () => {
    // Those and the name of contract 1.11 are flag-dependent, and a 1.9 server does not list
    // them as such.
    const later = [...ADDED_IN_1_10, 'console_read_trust_path_verify'];
    const flags = FLAGGED.filter((c) => !later.includes(c));
    const d = diagnoseContract(ok({ api_contract: '1.9', flag_dependent: flags }));
    expect(d.status).toBe('server-older');
    expect(d.missing).toEqual([]);
    expect([...d.unreported].sort()).toEqual([...later].sort());
  });

  it('a higher minor contract or an unknown capability is newer', () => {
    expect(diagnoseContract(ok({ api_contract: '1.14' })).status).toBe('server-newer');
    const d = diagnoseContract(ok({ capabilities: [...ALWAYS, 'something_new'] }));
    expect(d.status).toBe('server-newer');
    expect(d.unknownToDashboard).toEqual(['something_new']);
  });

  it('a different major contract is incompatible', () => {
    expect(diagnoseContract(ok({ api_contract: '2.0' })).status).toBe('incompatible');
  });

  it('a server without /api/version is unreported, and noticed', () => {
    const d = diagnoseContract({ kind: 'absent' });
    expect(d.status).toBe('unreported');
    expect(shouldNotify(d)).toBe(true);
  });

  it('a failed read or a malformed body says nothing', () => {
    expect(shouldNotify(diagnoseContract({ kind: 'failed' }))).toBe(false);
    for (const bad of [{ api_contract: 'v1' }, { api_contract: undefined }, { capabilities: 'runs' }, { capabilities: [1, 2] }]) {
      const d = diagnoseContract(ok(bad));
      expect(d.status).toBe('unknown');
      expect(shouldNotify(d)).toBe(false);
    }
    expect(diagnoseContract({ kind: 'ok', info: null } as unknown as VersionProbe).status).toBe('unknown');
  });

  it('an unknown build SHA is not shown as one', () => {
    expect(diagnoseContract(ok({ build_sha: 'unknown' })).buildSha).toBeNull();
  });

  it('a source checkout\'s git commit is not shown as a build', () => {
    const sha = 'a'.repeat(40);
    expect(diagnoseContract(ok({ build_sha: sha, build_sha_source: 'git' })).buildSha).toBeNull();
    expect(diagnoseContract(ok({ build_sha: sha, build_sha_source: 'stamp' })).buildSha).toBe(sha);
    // A server that predates the field reports none: keep showing its build.
    expect(diagnoseContract(ok({ build_sha: sha })).buildSha).toBe(sha);
  });
});

describe('VersionNotice', () => {
  it('explains what differs, what works and what to do — without blocking', async () => {
    serverVersion.mockResolvedValue(info({ version: '0.108.0', capabilities: ALWAYS.filter((c) => c !== 'replay_workspace') }));
    render(<VersionNotice />);
    const notice = await screen.findByRole('complementary', { name: 'Dashboard and server versions differ' });
    expect(notice).toHaveTextContent('What differs:');
    expect(notice).toHaveTextContent('Replay workspace');
    expect(notice).toHaveTextContent('novafabric 0.108.0');
    expect(notice).toHaveTextContent('What still works: Everything else works.');
    expect(notice).toHaveTextContent('What to do: Upgrade novafabric on the server host');
  });

  it('tells an older server that cannot report a feature from one that lacks it', async () => {
    serverVersion.mockResolvedValue(info({
      version: '0.122.0', api_contract: '1.7',
      capabilities: ALWAYS.filter((c) => !newerThan17(c)),
    }));
    render(<VersionNotice />);
    const notice = await screen.findByTestId('version-notice');
    expect(notice).toHaveTextContent('is older than this dashboard');
    expect(notice).toHaveTextContent('too old to report whether it serves: Token issuing, Seal SoD bypass');
    expect(notice).not.toHaveTextContent('does not serve');
  });

  it('can be dismissed', async () => {
    serverVersion.mockResolvedValue(info({ api_contract: '2.0' }));
    render(<VersionNotice />);
    await screen.findByTestId('version-notice');
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }));
    expect(screen.queryByTestId('version-notice')).toBeNull();
  });

  it('a server that predates /api/version gets the upgrade hint', async () => {
    serverVersion.mockRejectedValue(new Http404('404 Not Found'));
    render(<VersionNotice />);
    const notice = await screen.findByTestId('version-notice');
    expect(notice).toHaveTextContent('does not report its version');
    expect(notice).toHaveTextContent('nova --version');
  });

  it('shows nothing for a matching server', async () => {
    serverVersion.mockResolvedValue(info());
    render(<VersionNotice />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await Promise.resolve();
    expect(screen.queryByTestId('version-notice')).toBeNull();
  });

  it('shows nothing when the server could not be read, and retries next time', async () => {
    serverVersion.mockRejectedValue(new TypeError('Failed to fetch'));
    const { unmount } = render(<VersionNotice />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 0)); // let the failure settle
    expect(screen.queryByTestId('version-notice')).toBeNull();
    unmount();
    serverVersion.mockResolvedValue(info({ api_contract: '2.0' }));
    render(<VersionNotice />);
    await screen.findByTestId('version-notice');
    expect(serverVersion).toHaveBeenCalledTimes(2);
  });
});

describe('VersionNotice is not a live region', () => {
  it('announces the mismatch once through a separate polite region; the notice and its button are outside it', async () => {
    serverVersion.mockResolvedValue(info({ version: '0.108.0', capabilities: ALWAYS.filter((c) => c !== 'replay_workspace') }));
    render(<VersionNotice />);
    const live = screen.getByTestId('version-announcement');
    // Mounted empty before the answer arrives, so the later text is announced.
    expect(live).toHaveAttribute('aria-live', 'polite');
    expect(live).toHaveTextContent('');
    const notice = await screen.findByTestId('version-notice');
    expect(live).toHaveTextContent('Dashboard and server versions differ.');
    expect(live).toHaveTextContent('Replay workspace');
    expect(notice.tagName).toBe('ASIDE');
    expect(notice).not.toHaveAttribute('role', 'status');
    expect(notice).not.toHaveAttribute('aria-live');
    expect(notice.closest('[aria-live]')).toBeNull();
    const button = screen.getByRole('button', { name: /dismiss/i });
    expect(button.closest('[aria-live]')).toBeNull();
    expect(live.contains(button)).toBe(false);
  });

  it('dismissing empties the announcement', async () => {
    serverVersion.mockResolvedValue(info({ api_contract: '2.0' }));
    render(<VersionNotice />);
    await screen.findByTestId('version-notice');
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }));
    expect(screen.getByTestId('version-announcement')).toHaveTextContent('');
  });
});

describe('a failed read is retried with a bounded backoff', () => {
  const FAST = [10, 10] as const;

  it('retries while mounted and shows the notice once the server answers', async () => {
    serverVersion
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue(info({ api_contract: '2.0' }));
    render(<VersionNotice retryDelaysMs={FAST} />);
    expect(await screen.findByTestId('version-notice')).toBeInTheDocument();
    expect(serverVersion).toHaveBeenCalledTimes(2);
  });

  it('stops after the last delay — no unbounded polling', async () => {
    serverVersion.mockRejectedValue(new TypeError('Failed to fetch'));
    render(<VersionNotice retryDelaysMs={FAST} />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(1 + FAST.length));
    await new Promise((r) => setTimeout(r, 60));
    expect(serverVersion).toHaveBeenCalledTimes(1 + FAST.length);
    expect(screen.queryByTestId('version-notice')).toBeNull();
  });

  it('a 404 is final and not retried', async () => {
    serverVersion.mockRejectedValue(new Http404('404 Not Found'));
    render(<VersionNotice retryDelaysMs={FAST} />);
    await screen.findByTestId('version-notice');
    await new Promise((r) => setTimeout(r, 40));
    expect(serverVersion).toHaveBeenCalledTimes(1);
  });

  it('a pending retry is cancelled on unmount', async () => {
    serverVersion.mockRejectedValue(new TypeError('Failed to fetch'));
    const { unmount } = render(<VersionNotice retryDelaysMs={[200]} />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(1));
    unmount();
    await new Promise((r) => setTimeout(r, 300)); // past the 200 ms retry
    expect(serverVersion).toHaveBeenCalledTimes(1);
  });
});

describe('About this console', () => {
  it('shows dashboard and server versions, contract and flag hints', async () => {
    serverVersion.mockResolvedValue(info());
    render(<AboutVersions />);
    const about = await screen.findByTestId('about-versions');
    await waitFor(() => expect(about).toHaveTextContent('novafabric 0.109.0'));
    expect(about).toHaveTextContent(`API contract ${DASHBOARD_API_CONTRACT}`);
    expect(about).toHaveTextContent('build a39dc00dd13a');
    expect(about).toHaveTextContent('compatible');
    expect(about).toHaveTextContent('Live topology (start nova serve with --topology)');
    expect(about).toHaveTextContent('nova --version');
  });

  it('is a section of the keyboard-help overlay', async () => {
    serverVersion.mockResolvedValue(info());
    render(<KeyboardHelp onClose={() => {}} about={<AboutVersions />} />);
    expect(await screen.findByRole('heading', { name: 'About this console' })).toBeInTheDocument();
  });
});
