import RegistryBrowser from '../registry/RegistryBrowser';
import { registry } from '../../lib/fixtures';

/** Why the sample prompt's newer version is not in production. */
const NOTE = (
  <div className="mt-4 pt-4 border-t border-[var(--color-border)] rounded bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)] p-3">
    <p className="text-xs text-[var(--color-status-pending)] font-medium">
      Why is this still in development?
    </p>
    <p className="mt-1 text-xs text-[var(--color-text-muted)] leading-relaxed">
      The <code className="text-[var(--color-text)]">edge-case-coverage</code> suite failed
      (score 0.62, threshold 0.80). Promotion is blocked until eval passes. v0.1.0 stays in production.
    </p>
  </div>
);

/** The asset registry over the showcase's sample records. */
export default function ShowcaseRegistry() {
  return (
    <RegistryBrowser
      assets={registry.assets}
      evalResults={registry.eval_results}
      featured={{ name: 'code-review-prompt', version: '0.2.0', note: NOTE }}
    />
  );
}
