/**
 * "Can these scores be trusted?": only what was checked here is said to be checked.
 * The one check the console makes is a card signature against the user's public key;
 * every other one is named as not checked, with the command that makes it.
 */
import type { MouseEvent } from 'react';
import StatusMark, { type StatusTone } from '../../../ui/primitives/StatusMark';
import { isPlainLeftClick } from '../../InvestigationLinks';
import { COPY_ONLY, type CopyOnly } from './copyOnly';
import type { CardChecks, ScoresRead } from './ScoresPanel';
import { HEADING, MUTED, PANEL } from './reads';

/** Whether the server can read cards: not known while its capabilities are still asked for. */
export type CanCheck = 'yes' | 'no' | 'pending';

/** Green only when every card matches and the server had nothing to say about the scores. */
function signatures({ scores, truncated, warnings }: ScoresRead, checks: CardChecks, canCheck: CanCheck): { tone: StatusTone; text: string } {
  if (canCheck === 'pending') return { tone: 'neutral', text: 'Asking the server what it can check…' };
  if (canCheck === 'no') return { tone: 'neutral', text: 'No card signature can be checked here: this server has no read operations.' };
  const cards = [...new Set(scores.map((s) => s.eval_card_digest ?? ''))];
  const checked = cards.filter((digest) => checks[digest] !== undefined);
  const failed = checked.filter((digest) => !checks[digest]).length;
  if (checked.length === 0) {
    return { tone: 'neutral', text: 'No card signature checked for these scores. Check a card below with its public key.' };
  }
  const text = `${checked.length} of ${cards.length} cards these scores name checked against your key${
    failed ? `; ${failed} did not match` : ''
  }.`;
  const whole = checked.length === cards.length && !truncated && warnings.length === 0;
  return {
    tone: failed ? 'failure' : whole ? 'success' : 'neutral',
    text: truncated ? `${text} The list was cut, so there may be more cards.` : text,
  };
}

function Command({ item, onOpenForm }: { item: CopyOnly; onOpenForm?: (command: string) => void }) {
  const href = `?tab=commands&cmd=${encodeURIComponent(item.command)}`;
  const open = (event: MouseEvent) => {
    if (!onOpenForm || !isPlainLeftClick(event)) return;
    event.preventDefault();
    onOpenForm(item.command);
  };
  return (
    <li className="space-y-1">
      <p className="text-xs text-[var(--color-text)]">{item.why}</p>
      <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-2xs">
        <code className="font-mono text-[var(--color-text-muted)] [overflow-wrap:anywhere]">{item.line}</code>
        <a href={href} onClick={open} aria-label={`Open the form of ${item.command}`} className="text-[var(--color-accent)] underline">
          Open form
        </a>
      </p>
    </li>
  );
}

function CommandList({ kind, onOpenForm }: { kind: CopyOnly['kind']; onOpenForm?: (command: string) => void }) {
  return (
    <ul className="space-y-3">
      {COPY_ONLY.filter((item) => item.kind === kind).map((item) => (
        <Command key={item.command} item={item} onOpenForm={onOpenForm} />
      ))}
    </ul>
  );
}

export function WriteCommands({ onOpenForm }: { onOpenForm?: (command: string) => void }) {
  return (
    <section aria-label="Commands that stay copy only" className={PANEL}>
      <details>
        <summary className={`${HEADING} cursor-pointer`}>Commands that stay copy only</summary>
        <div className="space-y-3 pt-3">
          <p className={MUTED}>They write files or records, or need a file you hold. The console does not run them.</p>
          <CommandList kind="write" onOpenForm={onOpenForm} />
        </div>
      </details>
    </section>
  );
}

export default function TrustPanel({ read, checks, canCheck, onOpenForm }: {
  /** The server can read cards, so one can be checked below. */
  canCheck: CanCheck;
  read: ScoresRead;
  checks: CardChecks;
  onOpenForm?: (command: string) => void;
}) {
  const card = signatures(read, checks, canCheck);
  return (
    <section aria-label="Can these scores be trusted?" className={PANEL}>
      <h3 className={HEADING}>Can these scores be trusted?</h3>
      {read.warnings.map((warning) => (
        <p key={warning} className="flex items-start gap-2 text-xs text-[var(--color-text)]">
          <StatusMark tone={/does not verify/.test(warning) ? 'failure' : 'pending'} size={12} className="mt-0.5" />
          <span>The server warns about these scores: {warning}</span>
        </p>
      ))}
      <p className="flex items-start gap-2 text-xs text-[var(--color-text)]">
        <StatusMark tone={card.tone} size={12} className="mt-0.5" />
        <span>{card.text}</span>
      </p>
      <p className="flex items-start gap-2 text-xs text-[var(--color-text)]">
        <StatusMark tone="neutral" size={12} className="mt-0.5" />
        <span>Not checked here: rater agreement, benchmark contamination, the suite chain, the dataset version and the gate.</span>
      </p>
      <details>
        <summary className={`${MUTED} cursor-pointer`}>Checks to run in a terminal</summary>
        <div className="pt-3">
          <CommandList kind="check" onOpenForm={onOpenForm} />
        </div>
      </details>
    </section>
  );
}
