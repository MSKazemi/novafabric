import type { ReactNode } from 'react';
import CopyButton from '../../ui/CopyButton';
import { nextStepCommands, readOnlyLinkCommand } from './registryCommand';

/** A command to copy, never run here. It wraps, so a long path does not widen a phone screen. */
export function CommandLine({ command }: { command: string }) {
  return (
    <span className="mt-1 flex flex-wrap items-center gap-2">
      <code className="min-w-0 select-all break-all font-mono text-xs text-[var(--color-text)]">{command}</code>
      <CopyButton text={command} />
    </span>
  );
}

const LIST = 'mt-2 space-y-2 text-xs leading-relaxed text-[var(--color-text-muted)]';
const TERM = 'text-[var(--color-text)]';

interface NextStepsProps {
  /** Full path of the directory the server reads, or null when it is not known. */
  capsuleDir?: string | null;
  /** The matching views, as links; left out where there is no connected dashboard. */
  runsTab?: ReactNode;
  diffTab?: ReactNode;
}

/** Inspect, compare and verify a captured run, each with its CLI command. */
export function NextSteps({ capsuleDir = null, runsTab, diffTab }: NextStepsProps) {
  const commands = nextStepCommands(capsuleDir);
  return (
    <ul className={LIST}>
      <li>
        <strong className={TERM}>Inspect</strong> it{runsTab && <> in the {runsTab}, or</>} from the terminal. This reads the
        recording back; it does not run your agent again.
        <CommandLine command={commands.inspect} />
      </li>
      <li>
        <strong className={TERM}>Compare</strong> two runs{diffTab && <> in the {diffTab}, or</>} from the terminal.
        <CommandLine command={commands.compare} />
      </li>
      <li>
        <strong className={TERM}>Verify</strong> a sealed capsule offline, without this dashboard or a server. A capsule is
        sealed only when NovaSeal is configured; an unsealed capsule has no seal to verify.
        <CommandLine command={commands.verify} />
      </li>
    </ul>
  );
}

/** What each step needs, and how to give out no more than that. */
export function LeastPrivilege() {
  return (
    <ul className={LIST}>
      <li>
        <strong className={TERM}>Capturing</strong> needs no server, token or administrator account: run it as the user who
        runs your agent.
      </li>
      <li>
        <strong className={TERM}>Looking</strong> needs only the <code className="font-mono">read</code> scope. The link that{' '}
        <code className="font-mono">nova serve</code> prints holds <code className="font-mono">admin</code>, which can also
        delete runs. For yourself or someone who only looks, print a read-only link for the running server:
        <CommandLine command={readOnlyLinkCommand()} />
      </li>
      <li>
        <strong className={TERM}>The token file</strong> holds <code className="font-mono">admin</code> too. Do not share it or
        put it in a command, a link or a screenshot.
      </li>
    </ul>
  );
}
