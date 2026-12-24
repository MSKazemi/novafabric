/**
 * The open run's detail, read in parts (see `runPages.ts`): the first part is
 * shown as soon as it is there, the rest follows by itself up to
 * `AUTO_RECORDS`, and past that when the user asks. A part that fails keeps
 * what was read, and says so.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../../../lib/api';
import type { FullCapsule } from '../../../../lib/api';
import { readFailureText } from '../../../../lib/capabilityState';
import { classifyRunLookupError, parseRunParam, runLookupMessage } from '../../../../lib/investigationContext';
import { AUTO_RECORDS, FIRST_RECORDS, addPart, readUpTo, unloadedLists } from './runPages';

export interface RunRest {
  loading: boolean;
  /** Why the next part could not be read; what was read before is still shown. */
  error: string | null;
  /** The run was rewritten meanwhile: its parts do not fit together, so read it again. */
  changed: boolean;
  /** Read the next part, or after `changed` the run from its start. */
  onLoad: () => void;
}

export interface RunDetail {
  capsule: FullCapsule | null;
  error: string | null;
  rest: RunRest;
}

const IDLE: Omit<RunRest, 'onLoad'> = { loading: false, error: null, changed: false };

export function useRunDetail(runId: string | null): RunDetail {
  // Each state names its run: a render before the effect below must never show another run's.
  const [read, setRead] = useState<{ runId: string; capsule: FullCapsule | null; error: string | null } | null>(null);
  const [rest, setRest] = useState(IDLE);
  const [again, setAgain] = useState(0);
  // The read in progress; an answer for any other one is dropped.
  const current = useRef<object | null>(null);

  const readRest = useCallback(async (run: FullCapsule, reading: object, limit: number) => {
    setRest({ ...IDLE, loading: true });
    try {
      const part = await api.getRun(run.run_id, { limit, offset: readUpTo(run) ?? 0 });
      if (current.current !== reading) return;
      const joined = addPart(run, part);
      if (joined) setRead({ runId: run.run_id, capsule: joined, error: null });
      setRest({ ...IDLE, changed: joined === null });
    } catch (e) {
      if (current.current !== reading) return;
      // 409: the server saw the files change while it read them.
      const changed = (e as { status?: unknown } | null)?.status === 409;
      setRest({ loading: false, changed, error: changed ? null : readFailureText(e) });
    }
  }, []);

  useEffect(() => {
    const reading = {};
    current.current = reading;
    setRead(null);
    setRest(IDLE);
    if (!runId) return;
    const fail = (error: string) => setRead({ runId, capsule: null, error });
    // #255 — a hand-edited link can carry an ID no run can have: say so, and never ask the server.
    const param = parseRunParam(runId);
    if (param.state === 'malformed') {
      fail(runLookupMessage('malformed', param.reason));
      return;
    }
    api.getRun(runId, { limit: FIRST_RECORDS, offset: 0 })
      .then(c => {
        if (current.current !== reading) return;
        if (c.run_id !== runId) {
          fail('Run detail does not match the requested run ID.');
          return;
        }
        setRead({ runId, capsule: c, error: null });
        if (unloadedLists(c).length > 0) void readRest(c, reading, AUTO_RECORDS - FIRST_RECORDS);
      })
      .catch(e => {
        if (current.current !== reading) return;
        // 404 / 401 / 403 are named for what they are; the server's own message is kept.
        const failure = classifyRunLookupError(e);
        fail(runLookupMessage(failure.kind, failure.detail));
      });
    return () => { current.current = null; };
  }, [runId, again, readRest]);

  const mine = read?.runId === runId ? read : null;
  const capsule = mine?.capsule ?? null;
  const onLoad = () => {
    if (rest.loading) return;
    if (rest.changed) setAgain(n => n + 1);
    else if (capsule && current.current) void readRest(capsule, current.current, AUTO_RECORDS);
  };
  return { capsule, error: mine?.error ?? null, rest: { ...rest, onLoad } };
}
