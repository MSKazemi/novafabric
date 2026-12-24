/**
 * Says that the run's seal does not support what a report read from it.
 *
 * Reports are still produced over a broken seal (a filing deadline does not wait), so the
 * response's `seal_status` has to be on screen next to the result. Renders nothing when the
 * response carries none.
 */
const TITLES: Record<string, string> = {
  invalid: 'The seal of this run failed verification.',
  digest_mismatch: 'Files of this run changed after it was sealed.',
  not_covered: 'The seal does not cover every file of this run.',
};

/** The host's configuration, not the run: it may never have been sealed. */
const NOT_CHECKED =
  'The seal of this run could not be checked, because the NovaSeal configuration of the server cannot be used. A removed seal cannot be ruled out.';

export default function SealStatusNotice({ source }: { source: unknown }) {
  const { seal_status: status, seal_reason: reason } = (source ?? {}) as {
    seal_status?: string;
    seal_reason?: string;
  };
  if (!status) return null;
  return (
    <div
      role="alert"
      className="text-xs text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2"
    >
      <p className="font-semibold">
        {reason === 'seal_config_unusable' ? NOT_CHECKED : (TITLES[status] ?? `Seal status: ${status}`)}
      </p>
      {status !== 'not_covered' && <p>Do not rely on values read from the run.</p>}
      {reason && <p className="font-mono text-[10px] break-all">{reason}</p>}
    </div>
  );
}
