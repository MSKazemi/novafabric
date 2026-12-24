import { useState, useCallback, useEffect, useRef, type ComponentType } from 'react';
import { ping, validateToken, setConnection, getConnection } from '../../lib/api';
import { signInWithToken } from '../../lib/browserSession';
import SupportHandoff from './SupportHandoff';
import { FIELD_EDGE } from '../../lib/fieldClass';
import { classifySupportFailure, type ConnectFailure } from '../../lib/supportFailure';

interface ConnectPanelProps {
  onConnected: (info: { version: string; base: string }) => void;
  bootError: ConnectFailure | null;
  setBootError: (failure: ConnectFailure | null) => void;
}

/** The server that serves this page: only with it can a pasted token become a cookie session. */
function defaultServer(): string {
  // The dev server serves the page but not the API.
  return import.meta.env.DEV ? 'http://127.0.0.1:4321' : window.location.origin;
}

const ROUTE_BUTTON =
  'rounded border border-[var(--color-border-strong)] px-3 py-1.5 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';

export default function ConnectPanel({ onConnected, bootError, setBootError }: ConnectPanelProps) {
  const [token, setToken] = useState('');
  const [base, setBase] = useState(defaultServer);
  const [busy, setBusy] = useState(false);

  // The two ways in without a server. Each loads only when asked for, so the command registry
  // and the sample records stay out of the first page load. Loaded by hand, not with lazy():
  // the server may be the thing that is gone, and a failed load must leave the form in place.
  const [Sample, setSample] = useState<ComponentType<{ onExit: () => void }> | null>(null);
  const [Guide, setGuide] = useState<ComponentType | null>(null);
  const [guideOpen, setGuideOpen] = useState(false);
  const [routeMessage, setRouteMessage] = useState('');
  const sampleButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);

  // Leaving sample mode puts focus back on the control that entered it.
  useEffect(() => {
    if (Sample || !returnFocus.current) return;
    returnFocus.current = false;
    sampleButton.current?.focus();
  }, [Sample]);

  const load = async (open: () => Promise<void>) => {
    setRouteMessage('');
    try {
      await open();
    } catch {
      setRouteMessage('This part of the dashboard could not be loaded. Check that nova serve is running, then reload the page.');
    }
  };
  const openSample = () => load(async () => {
    const view = (await import('./onboarding/sample/SampleExplorer')).default;
    setSample(() => view);
  });
  const toggleGuide = () => load(async () => {
    if (!Guide) {
      const view = (await import('./onboarding/ConnectGuide')).default;
      setGuide(() => view);
    }
    setGuideOpen((open) => !open);
  });

  const onSubmit = useCallback(async (e: React.FormEvent) => {
    e.preventDefault();
    // The button stays focusable while a request runs, and Enter in a field submits too.
    if (busy) return;
    setBootError(null);
    setBusy(true);
    try {
      // Health first: a server that is not there is reported after the short deadline.
      const server = base.trim().replace(/\/$/, '');
      const h = await ping(server);
      await validateToken(server, token.trim());
      setConnection(await signInWithToken(server, token.trim(), getConnection().token ?? ''), server);
      onConnected({ version: h.version, base: server });
    } catch (e) {
      setBootError({
        message: `Could not connect: ${(e as Error).message}`,
        kind: classifySupportFailure(e),
      });
    } finally {
      setBusy(false);
    }
  }, [busy, token, base, onConnected, setBootError]);

  if (Sample) {
    return (
      <main className="min-h-screen bg-[var(--color-bg)] p-4">
        <div className="mx-auto max-w-5xl">
          <h1 className="mb-3 text-lg font-medium text-[var(--color-text)]">NovaFabric sample data</h1>
          <Sample onExit={() => { returnFocus.current = true; setSample(null); }} />
        </div>
      </main>
    );
  }

  return (
    // The connect screen's one landmark: without it the page had an h1 but no main region (#280).
    <main className="flex items-center justify-center h-full min-h-screen bg-[var(--color-bg)]">
      <div className="w-full max-w-md rounded-xl border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-8 shadow-[var(--shadow-2)]">
        <div className="mb-6">
          <span className="flex items-center gap-2">
            <svg viewBox="0 0 32 32" width="24" height="24" fill="none" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" className="shrink-0">
              <rect width="32" height="32" rx="7" fill="var(--color-bg-sunken)"/>
              <polygon points="16,3.5 27.5,10 27.5,22 16,28.5 4.5,22 4.5,10" stroke="var(--color-accent)" strokeWidth="1.5" fill="none" strokeLinejoin="round"/>
              <path d="M10 23 L10 9 L22 23 L22 9" stroke="var(--color-accent)" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" fill="none"/>
            </svg>
            <span className="text-2xs font-mono uppercase tracking-widest text-[var(--color-text-faint)]">NovaFabric</span>
          </span>
          <h1 className="mt-3 text-2xl font-medium text-[var(--color-text)] tracking-tight">Connect to <code className="font-mono text-[var(--color-text-muted)]">nova serve</code></h1>
          <p className="mt-2 text-sm text-[var(--color-text-muted)] leading-relaxed">
            Run{' '}
            <code className="font-mono text-xs bg-[var(--color-bg-sunken)] px-1.5 py-0.5 rounded">nova serve --experimental</code>{' '}
            in your terminal and open the link it prints. A link works once; for another run{' '}
            <code className="font-mono text-xs bg-[var(--color-bg-sunken)] px-1.5 py-0.5 rounded">nova serve --new-link</code>,
            or paste the server URL and token here.
          </p>
        </div>

        <form onSubmit={onSubmit} className="space-y-4">
          <label className="block">
            <span className="text-2xs uppercase tracking-wider text-[var(--color-text-faint)]">Server URL</span>
            <input
              type="url"
              value={base}
              onChange={(e) => setBase(e.target.value)}
              placeholder="http://127.0.0.1:4321"
              className={`${FIELD_EDGE} mt-1 w-full rounded-md bg-[var(--color-bg)] px-3 py-2 font-mono text-sm focus:outline-none`}
              required
            />
          </label>

          <div>
            <label className="block">
              <span className="text-2xs uppercase tracking-wider text-[var(--color-text-faint)]">Session token</span>
              <input
                type="password"
                aria-describedby={bootError ? 'connect-token-hint connect-error' : 'connect-token-hint'}
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="paste token from terminal"
                autoComplete="off"
                className={`${FIELD_EDGE} mt-1 w-full rounded-md bg-[var(--color-bg)] px-3 py-2 font-mono text-sm focus:outline-none`}
                required
              />
            </label>
            {/* Outside the label: the field's name is "Session token", this is its description. */}
            <p id="connect-token-hint" className="mt-1 text-2xs text-[var(--color-text-faint)]">Also at <code>$NOVAFABRIC_HOME/.serve-token</code> (mode 0600) — <code>~/.novafabric/.serve-token</code> when that variable is unset</p>
          </div>

          {bootError && (
            // break-words: the message can hold a long command or address, wider than a phone screen.
            <div
              id="connect-error"
              role="alert"
              className="break-words rounded border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[var(--color-danger-tint)] p-3 text-xs text-[var(--color-status-failure)]"
            >
              {bootError.message}
            </div>
          )}

          {/* While a request runs the button is aria-disabled, not disabled: a disabled button
              drops the keyboard focus, and the user would retry from the top of the page. */}
          <button
            type="submit"
            disabled={!token || !base}
            aria-disabled={busy || undefined}
            className="w-full inline-flex items-center justify-center px-4 py-2.5 rounded-md text-sm font-medium bg-[var(--color-accent)] text-[var(--color-accent-fg)] hover:bg-[var(--color-accent-hover)] disabled:opacity-60 aria-disabled:opacity-60 transition-colors"
          >
            {busy ? 'Connecting…' : 'Connect →'}
          </button>
          {/* Always mounted: the new text of a focused button is not read out. */}
          <p className="sr-only" aria-live="polite">{busy ? 'Connecting to the server.' : ''}</p>
        </form>
        {bootError && <SupportHandoff context={bootError.kind ?? 'disconnected'} />}

        <div className="mt-6 border-t border-[var(--color-border)] pt-4">
          <p className="text-xs text-[var(--color-text-muted)]">
            No server or no runs yet? Look around on synthetic sample runs, or copy a command that captures your own.
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button ref={sampleButton} type="button" onClick={() => void openSample()} className={ROUTE_BUTTON}>
              Explore sample data
            </button>
            <button type="button" aria-expanded={guideOpen} onClick={() => void toggleGuide()} className={ROUTE_BUTTON}>
              Capture a run
            </button>
          </div>
          <p role="status" className="mt-2 text-xs text-[var(--color-text-muted)]">{routeMessage}</p>
          {guideOpen && Guide && <Guide />}
        </div>
      </div>
    </main>
  );
}
