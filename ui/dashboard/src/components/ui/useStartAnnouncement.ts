/**
 * A busy button shows a spinner and keeps its label, so a screen reader hears nothing
 * when it is pressed. Give the button `ref`, call `pressed()` when it is activated: once
 * `pending` turns true, its name is said with "in progress". How the action ended is the
 * toast's or the error box's to say, unless the button passes `ended`, which is said when
 * `pending` turns false. A button that was not pressed stays silent, so several may share
 * one pending flag.
 */
import { useCallback, useEffect, useRef } from 'react';
import { useToast } from '../../lib/ToastContext';

export function useStartAnnouncement(pending: boolean, ended = '') {
  const { announce } = useToast();
  const ref = useRef<HTMLButtonElement>(null);
  const asked = useRef(false);
  const spoke = useRef(false);
  useEffect(() => {
    if (pending && asked.current) {
      const button = ref.current;
      announce(`${button?.getAttribute('aria-label') ?? button?.textContent ?? ''}: in progress.`);
      asked.current = false;
      spoke.current = true;
    } else if (!pending && spoke.current) {
      announce(ended);
      spoke.current = false;
    }
  }, [pending, ended, announce]);
  const pressed = useCallback(() => { asked.current = true; }, []);
  return { ref, pressed };
}

/**
 * Says how a quiet action ended: `text` is announced when `pending` turns false. Null says
 * nothing, as after a failure, which the toast or the error box says. Call it in the
 * component that holds the button, so that it speaks after the button's own status is cleared.
 */
export function useSpokenEnd(pending: boolean, text: string | null) {
  const { announce } = useToast();
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !pending && text) announce(text);
    was.current = pending;
  }, [pending, text, announce]);
}
