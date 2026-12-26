/** A read operation that was refused or failed, drawn with the shared failed-read state. */
import { shownText } from '../../../lib/shownText';
import LoadError from '../../ui/LoadError';
import { FAILURE_TEXT, type ReadOutcome } from './consoleRead';

export type FailedRead = Exclude<ReadOutcome, { state: 'done' } | { state: 'cancelled' }>;

/** `LoadError` reads "refused" and "not on this server" from the HTTP status of an error. */
const STATUS: Partial<Record<FailedRead['state'], number>> = { denied: 403, unavailable: 501 };

export default function ConsoleReadError({ outcome, what, cli, onRetry }: {
  outcome: FailedRead;
  /** The end of "Could not load …". */
  what: string;
  cli?: string;
  onRetry?: () => void;
}) {
  const text = FAILURE_TEXT[outcome.state];
  const reason = outcome.message ? `${text.title} ${shownText(outcome.message)}` : text.title;
  return (
    <LoadError
      what={what}
      error={Object.assign(new Error(reason), { status: STATUS[outcome.state] })}
      note={text.next}
      cli={cli}
      onRetry={onRetry}
      variant="bordered"
    />
  );
}
