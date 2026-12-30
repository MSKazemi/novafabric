/**
 * Says to a screen reader that a long operation started and how it ended. A button whose
 * label turns to "Exporting…" is not read out by every reader, and a result that appears
 * below it is silent. A failure is left to the error box, which is an alert.
 */
import { useEffect, useRef, useState } from 'react';

export default function OperationStatus({ busy, name, done }: {
  busy: boolean;
  name: string;
  /** What the operation left: a result (true), the verdict in words, or nothing. */
  done?: boolean | string | null;
}) {
  const [said, setSaid] = useState('');
  const started = useRef(false);
  useEffect(() => {
    if (busy) setSaid(`${name}: in progress.`);
    else if (started.current) setSaid(typeof done === 'string' ? done : done ? `${name}: finished.` : '');
    started.current = busy;
  }, [busy, done, name]);
  return <span role="status" className="sr-only">{said}</span>;
}

/** The dots a busy button shows, keeping its label as its name. */
export function BusyDots({ label }: { label: string }) {
  return (
    <>
      <span aria-hidden="true">…</span>
      <span className="sr-only">{label}</span>
    </>
  );
}
