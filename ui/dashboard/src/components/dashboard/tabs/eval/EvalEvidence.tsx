/**
 * The reading half of the Eval screen (experimental): a run's scores, what can be said
 * about trusting them, eval cards and score definitions. The reads are the console read
 * operations, so a server without them gets one notice and no request.
 */
import { useCallback, useState, type ReactNode } from 'react';
import FeatureUnavailable from '../../../ui/FeatureUnavailable';
import { useCapabilityState } from '../../../../lib/featureGate';
import { readOperationOf } from '../../commands/consoleRead';
import CardsPanel from './CardsPanel';
import DefinitionsPanel from './DefinitionsPanel';
import ScoresPanel, { NO_SCORES, type CardChecks, type ScoresRead } from './ScoresPanel';
import TrustPanel, { WriteCommands } from './TrustPanel';
import { MUTED } from './reads';

export default function EvalEvidence({ onOpenForm, children }: {
  /** Opens a command's form in the Commands tab without loading the page again. */
  onOpenForm?: (command: string) => void;
  /** The parts of the tab that act: run, compare, submit. */
  children?: ReactNode;
}) {
  // One server option mounts every read operation: one of them answers for all.
  const served = useCapabilityState(readOperationOf('nova eval score list').capability).state;
  const [read, setRead] = useState<ScoresRead>(NO_SCORES);
  const [checks, setChecks] = useState<CardChecks>({});
  const onCheck = useCallback((digest: string, matched: boolean) => {
    setChecks((before) => ({ ...before, [digest]: matched }));
  }, []);
  // A mark says "matches your key": it goes when the key it was made with does.
  const onKeyChange = useCallback(() => setChecks({}), []);
  const readable = served === 'available' || served === 'unknown';

  return (
    <div className="space-y-4">
      {served === 'pending' && <p role="status" className={MUTED}>Asking the server what it can read…</p>}
      {(served === 'not-enabled' || served === 'not-served') && (
        <FeatureUnavailable
          feature="Reading scores, eval cards and score definitions"
          reason="This server does not serve the console's read operations."
          enable="nova serve --experimental --console-read"
          cli="nova eval score list --capsule ‹capsule›"
        />
      )}
      {readable && <ScoresPanel checks={checks} onRead={setRead} />}
      <TrustPanel
        read={read}
        checks={checks}
        canCheck={readable ? 'yes' : served === 'pending' ? 'pending' : 'no'}
        onOpenForm={onOpenForm}
      />
      {children}
      {readable && <CardsPanel onCheck={onCheck} onKeyChange={onKeyChange} />}
      {readable && <DefinitionsPanel />}
      <WriteCommands onOpenForm={onOpenForm} />
    </div>
  );
}
