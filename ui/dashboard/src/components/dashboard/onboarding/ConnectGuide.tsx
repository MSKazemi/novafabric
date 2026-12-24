import { useId } from 'react';
import { WORKLOAD_PRESETS, buildCaptureCommand } from './captureCommand';
import { CommandLine, LeastPrivilege, NextSteps } from './FirstSteps';

const HEADING = 'text-sm font-medium text-[var(--color-text)]';
const CAPTURE = buildCaptureCommand({ commandLine: WORKLOAD_PRESETS[0].commandLine, level: 'standard' });

/**
 * The capture route of the connect screen: what to copy when no server is running yet.
 * Copy-only, makes no request and is given neither the server address nor the token.
 */
export default function ConnectGuide() {
  const heading = useId();
  return (
    <section
      aria-labelledby={heading}
      data-testid="connect-guide"
      className="mt-3 space-y-4 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg)] p-3"
    >
      <div>
        <h2 id={heading} className={HEADING}>Capture a run on this computer</h2>
        <p className="mt-1 text-xs leading-relaxed text-[var(--color-text-muted)]">
          Replace <code className="font-mono">{WORKLOAD_PRESETS[0].commandLine}</code> with the command that starts your agent,
          and run it in your own terminal. No server is needed.
        </p>
        {CAPTURE.ok && <CommandLine command={CAPTURE.command} />}
        <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-muted)]">
          Model-call capture stores full prompts and responses in the capsule, so treat the capsule directory as sensitive.
        </p>
      </div>
      <div>
        <h3 className={HEADING}>After your first run</h3>
        <NextSteps />
      </div>
      <div>
        <h3 className={HEADING}>Give each step only the access it needs</h3>
        <LeastPrivilege />
      </div>
      <p className="text-xs leading-relaxed text-[var(--color-text-muted)]">
        Copy only: the dashboard runs none of these commands. RUN_ID, RUN_A and RUN_B stand for the run ids that nova capture
        prints.
      </p>
    </section>
  );
}
