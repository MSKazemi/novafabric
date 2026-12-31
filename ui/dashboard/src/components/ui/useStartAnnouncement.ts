/**
 * A busy button shows a spinner and keeps its label, so a screen reader hears nothing
 * when it is pressed. Give the button `ref`, call `pressed()` when it is activated: once
 * `pending` turns true, its name is said with "in progress". How the action ended is the
 * toast's or the error box's to say. A button that was not pressed stays silent, so
 * several may share one pending flag.
 */
import { useCallback, useEffect, useRef } from 'react';
import { useToast } from '../../lib/ToastContext';

export function useStartAnnouncement(pending: boolean) {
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
      announce('');
      spoke.current = false;
    }
  }, [pending, announce]);
  const pressed = useCallback(() => { asked.current = true; }, []);
  return { ref, pressed };
}
