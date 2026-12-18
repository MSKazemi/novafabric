import { ServeApiError } from '../../lib/api';

/**
 * A read that was refused or failed, shown as that. An empty or "not configured"
 * state is a claim about the data, and only a successful answer can make it.
 */
export default function LoadError({ what, error, cli }: { what: string; error: unknown; cli?: string }) {
  const status = error instanceof ServeApiError ? error.status : null;
  const headline =
    status === 401 || status === 403
      ? `Refused: ${what}`
      : status === 404 || status === 501
        ? `Not available on this server: ${what}`
        : `Could not load ${what}`;
  const reason = error instanceof Error ? error.message : String(error);
  return (
    <div role="alert" className="text-xs leading-relaxed">
      <p className="text-[var(--color-status-failure)]">{headline}</p>
      <p className="text-[var(--color-text-muted)]">{reason}</p>
      {cli && (
        <p className="text-[var(--color-text-faint)]">
          In a terminal: <code className="font-mono">{cli}</code>
        </p>
      )}
    </div>
  );
}
