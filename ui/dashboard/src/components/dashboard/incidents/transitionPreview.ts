/**
 * What moving an incident forward will do, in words, before it is confirmed (issue #276,
 * experimental). Built only from the listed record; the server decides whether it happens.
 */
import type { IncidentView } from '../../../lib/api';
import { novaCommand } from '../../../lib/shell';

export type IncidentTarget = 'reported' | 'closed';

export interface TransitionPreview {
  title: string;
  confirmLabel: string;
  /** `open → reported`, from the status in the last list read. */
  change: string;
  effect: string;
  /** The request the confirm button sends. */
  request: string;
  /** A terminal command that changes this status, or null when there is none. */
  command: string | null;
  commandNote: string;
}

export function transitionPreview(incident: IncidentView, to: IncidentTarget): TransitionPreview {
  const path = `/api/incidents/${encodeURIComponent(incident.id)}/transition`;
  const shared = {
    change: `${incident.status} → ${to}`,
    request: `POST ${path} {"to_status":"${to}","from_status":"${incident.status}"}`,
  };
  if (to === 'reported') {
    return {
      ...shared,
      title: 'Mark incident reported?',
      confirmLabel: 'Mark reported',
      effect:
        'Records that the report was filed, and the reporting countdown stops showing. ' +
        'Nothing is sent to any authority.',
      command: novaCommand('nova incident export', { args: [incident.id], options: [['--format', 'aim']] }),
      commandNote:
        'Not the same action: the command also writes the report file, and marks the incident reported if it is still open.',
    };
  }
  return {
    ...shared,
    title: 'Close incident?',
    confirmLabel: 'Close incident',
    effect: 'Closes the record. No further status change is possible.',
    command: null,
    commandNote: 'No `nova` command closes an incident.',
  };
}
