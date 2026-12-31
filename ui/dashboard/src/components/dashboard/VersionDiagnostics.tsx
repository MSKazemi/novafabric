/**
 * Version diagnostics (#263, #283): a non-blocking notice when this dashboard
 * and the server it talks to differ, and the "About this console" facts.
 *
 * Both read the same diagnosis (lib/versionContract.ts, one `/api/version`
 * call). The notice says, in words, what differs, what still works and what to
 * upgrade; it never disables anything — the server stays authoritative and
 * answers every action itself. Nothing is shown when the server's answer could
 * not be read: silence is better than a guess.
 */
import { useState } from 'react';
import {
  DASHBOARD_BUILD_DIGEST,
  FLAG_HINTS,
  capabilityLabel,
  lacksConsoleRead,
  shouldNotify,
  useContractDiagnosis,
  type ContractDiagnosis,
} from '../../lib/versionContract';

const DISMISS_KEY = 'novafabric.version-notice-dismissed';

function signature(d: ContractDiagnosis): string {
  return [d.status, d.serverVersion ?? '', d.serverContract ?? '', d.dashboardVersion].join('|');
}

function readDismissed(): string | null {
  try {
    return sessionStorage.getItem(DISMISS_KEY);
  } catch {
    return null;
  }
}

function labels(names: string[]): string {
  return names.map(capabilityLabel).join(', ');
}

const server = (d: ContractDiagnosis) =>
  `the server (novafabric ${d.serverVersion ?? 'version not reported'}, API contract ${d.serverContract ?? 'not reported'})`;
const dashboard = (d: ContractDiagnosis) =>
  `this dashboard (built from novafabric ${d.dashboardVersion}, API contract ${d.dashboardContract})`;

/** What an older server cannot say about itself, or nothing. */
function notReported(d: ContractDiagnosis): string {
  const open = d.unreported.filter((c) => !lacksConsoleRead(c, d.serverContract));
  const reads = open.length < d.unreported.length
    ? ' It has no console read operations, so those are not offered.'
    : '';
  if (open.length === 0) return reads;
  return `${reads} This server is too old to report whether it serves: ${labels(open)}. Those are still offered here, and the server answers them itself.`;
}

/** The three plain-language lines for a diagnosis that needs a notice. */
export function explain(d: ContractDiagnosis): { differs: string; works: string; fix: string } {
  switch (d.status) {
    case 'incompatible':
      return {
        differs: `${dashboard(d)} and ${server(d)} speak different major API contract versions.`,
        works: 'Views may fail or show partial data; nothing is changed on the server by this notice.',
        fix: 'Open the dashboard that nova serve itself serves (the URL it prints at start-up), or install the same novafabric release on both sides.',
      };
    case 'server-older':
      return {
        differs:
          d.missing.length > 0
            ? `${server(d)} does not serve: ${labels(d.missing)}.`
            : `${server(d)} is older than ${dashboard(d)}.`,
        works:
          (d.missing.length > 0
            ? `Everything else works. ${d.missing.length === 1 ? 'That view' : 'Those views'} will say it is not available here, or show an error from the server.`
            : 'Views this dashboard uses are served; fields added since may be missing.') + notReported(d),
        fix: `Upgrade novafabric on the server host to ${d.dashboardVersion === 'unknown' ? 'the release this dashboard came from' : d.dashboardVersion} or later, then restart nova serve.`,
      };
    case 'server-newer':
      return {
        differs:
          d.unknownToDashboard.length > 0
            ? `${server(d)} serves features this dashboard predates: ${labels(d.unknownToDashboard)}.`
            : `${server(d)} is newer than ${dashboard(d)}.`,
        works: 'This dashboard is older than the server: some views may fail, and newer features are not shown.',
        fix: 'Use the dashboard that ships with the server: open the URL nova serve prints at start-up, and reload the page in case this copy is cached.',
      };
    case 'unreported':
      return {
        differs: `The server does not report its version or API contract, so it is older than ${dashboard(d)}.`,
        works: 'Most views work; views added in recent releases may show an error from the server.',
        fix: 'Upgrade novafabric on the server host, then restart nova serve. On that host, nova --version prints the installed release.',
      };
    default:
      return { differs: '', works: '', fix: '' };
  }
}

/**
 * Non-blocking notice shown above the current view when versions differ.
 *
 * The notice itself is a plain labelled region (`aside`), not a live region,
 * so its Dismiss button and its detail lines are never re-announced. A
 * separate visually hidden polite live region is mounted empty from the start
 * and receives one summary sentence when a mismatch is first found, so a
 * screen reader hears it once. A found mismatch is final (only failed reads
 * are retried), and dismissing empties the region silently.
 */
export function VersionNotice({ retryDelaysMs }: { retryDelaysMs?: readonly number[] } = {}) {
  const d = useContractDiagnosis(retryDelaysMs);
  const [dismissed, setDismissed] = useState<string | null>(readDismissed);
  const visible = !!d && shouldNotify(d) && dismissed !== signature(d);
  const announcement = visible && d ? `Dashboard and server versions differ. ${explain(d).differs}` : '';
  return (
    <>
      <p className="sr-only" aria-live="polite" aria-atomic="true" data-testid="version-announcement">
        {announcement}
      </p>
      {visible && d && <NoticeBody d={d} onDismiss={setDismissed} />}
    </>
  );
}

function NoticeBody({ d, onDismiss }: { d: ContractDiagnosis; onDismiss: (sig: string) => void }) {
  const { differs, works, fix } = explain(d);
  const dismiss = () => {
    const sig = signature(d);
    try {
      sessionStorage.setItem(DISMISS_KEY, sig);
    } catch {
      /* private mode: dismiss for this page only */
    }
    onDismiss(sig);
  };
  return (
    <aside
      aria-labelledby="version-notice-heading"
      data-testid="version-notice"
      className="mx-4 mt-3 rounded border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)] px-3 py-2.5 text-[11px] text-[var(--color-text-muted)]"
    >
      <div className="flex items-start justify-between gap-3">
        <p id="version-notice-heading" className="text-xs font-medium text-[var(--color-text)]">
          Dashboard and server versions differ
        </p>
        <button
          type="button"
          onClick={dismiss}
          className="shrink-0 text-2xs text-[var(--color-text-faint)] hover:text-[var(--color-text)] underline"
        >
          Dismiss<span className="sr-only"> version notice</span>
        </button>
      </div>
      <dl className="mt-1.5 space-y-1">
        <div>
          <dt className="inline font-medium text-[var(--color-text)]">What differs: </dt>
          <dd className="inline">{differs}</dd>
        </div>
        <div>
          <dt className="inline font-medium text-[var(--color-text)]">What still works: </dt>
          <dd className="inline">{works}</dd>
        </div>
        <div>
          <dt className="inline font-medium text-[var(--color-text)]">What to do: </dt>
          <dd className="inline">{fix}</dd>
        </div>
      </dl>
      <p className="mt-1.5 text-2xs text-[var(--color-text-faint)]">
        Full version details: press ? (About this console).
      </p>
    </aside>
  );
}

const STATUS_WORDS: Record<ContractDiagnosis['status'], string> = {
  compatible: 'compatible',
  'server-older': 'server is older than this dashboard',
  'server-newer': 'server is newer than this dashboard',
  incompatible: 'different major API contract',
  unreported: 'server does not report its version',
  unknown: 'could not be read',
};

/** "About this console" — versions, contract and capabilities, for the help overlay. */
export function AboutVersions() {
  const d = useContractDiagnosis();
  return (
    <section aria-labelledby="about-console-heading" data-testid="about-versions">
      <h3
        id="about-console-heading"
        className="text-2xs font-semibold uppercase tracking-widest text-[var(--color-text-faint)] mb-2"
      >
        About this console
      </h3>
      {!d ? (
        <p className="text-xs text-[var(--color-text-muted)]">Reading the server&rsquo;s version…</p>
      ) : (
        <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-xs">
          <dt className="text-[var(--color-text-faint)]">Dashboard</dt>
          <dd className="text-[var(--color-text-muted)] font-mono">
            novafabric {d.dashboardVersion} · API contract {d.dashboardContract}
            {' · '}
            <span title={DASHBOARD_BUILD_DIGEST === 'unknown' ? undefined : `sha256 of the frontend build inputs: ${DASHBOARD_BUILD_DIGEST}`}>
              {DASHBOARD_BUILD_DIGEST === 'unknown'
                ? 'frontend build digest not recorded'
                : `frontend build ${DASHBOARD_BUILD_DIGEST.slice(0, 12)}`}
            </span>
          </dd>
          <dt className="text-[var(--color-text-faint)]">Server</dt>
          <dd className="text-[var(--color-text-muted)] font-mono">
            {d.serverVersion ? `novafabric ${d.serverVersion}` : 'version not reported'}
            {d.serverContract ? ` · API contract ${d.serverContract}` : ''}
            {d.buildSha ? ` · build ${d.buildSha.slice(0, 12)}` : ''}
          </dd>
          <dt className="text-[var(--color-text-faint)]">Compatibility</dt>
          <dd className="text-[var(--color-text-muted)]">{STATUS_WORDS[d.status]}</dd>
          {d.served.length > 0 && (
            <>
              <dt className="text-[var(--color-text-faint)]">Served here</dt>
              <dd className="text-[var(--color-text-muted)]">{labels(d.served)}</dd>
            </>
          )}
          {d.missing.length > 0 && (
            <>
              <dt className="text-[var(--color-text-faint)]">Not served</dt>
              <dd className="text-[var(--color-text-muted)]">{labels(d.missing)} (upgrade the server)</dd>
            </>
          )}
          {d.unreported.length > 0 && (
            <>
              <dt className="text-[var(--color-text-faint)]">Not reported</dt>
              <dd className="text-[var(--color-text-muted)]">{labels(d.unreported)} (this server is too old to say)</dd>
            </>
          )}
          {d.notEnabled.length > 0 && (
            <>
              <dt className="text-[var(--color-text-faint)]">Not enabled</dt>
              <dd className="text-[var(--color-text-muted)]">
                {d.notEnabled.map((c) => `${capabilityLabel(c)} (${FLAG_HINTS[c] ?? 'a nova serve option'})`).join('; ')}
              </dd>
            </>
          )}
          <dt className="text-[var(--color-text-faint)]">CLI</dt>
          <dd className="text-[var(--color-text-muted)]">
            <code className="font-mono">nova --version</code> on the server host prints the installed release.
          </dd>
        </dl>
      )}
    </section>
  );
}
