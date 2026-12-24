import { useState, useRef, useEffect } from 'react';
import { clsx } from 'clsx';

interface SuggestInputProps extends Omit<React.InputHTMLAttributes<HTMLInputElement>, 'onChange' | 'onKeyDown'> {
  value: string;
  onChange: (v: string) => void;
  suggestions: string[];
  /** Called when the user presses Enter (after closing the dropdown). */
  onEnter?: () => void;
}

/**
 * Text input with a live-filtered suggestion dropdown.
 * Shows up to 8 suggestions (top of list when empty, filtered when typing).
 * Click-outside closes the dropdown; Escape closes without selecting.
 * Enter fires onEnter and bubbles naturally so forms still submit.
 */
export function SuggestInput({ value, onChange, suggestions, onEnter, className, ...rest }: SuggestInputProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // Focus goes back to the field, whose onFocus would reopen the list: close after.
  const close = () => {
    inputRef.current?.focus();
    setOpen(false);
  };

  useEffect(() => {
    function handler(e: MouseEvent) {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const q = value.trim().toLowerCase();
  const filtered = q
    ? suggestions.filter(s => s.toLowerCase().includes(q)).slice(0, 8)
    : suggestions.slice(0, 8);

  return (
    <div
      ref={wrapRef}
      className="relative min-w-0"
      // Focus left the field and its list: an open list would cover what comes next.
      onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOpen(false); }}
    >
      <input
        {...rest}
        ref={inputRef}
        type="text"
        value={value}
        onChange={e => { onChange(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)}
        onKeyDown={e => {
          if (e.key === 'Escape') { setOpen(false); e.preventDefault(); return; }
          if (e.key === 'Enter') { setOpen(false); onEnter?.(); }
        }}
        // An input is 20 characters wide by default, whatever room its column has.
        className={clsx('max-w-full', className)}
      />
      {open && filtered.length > 0 && (
        <ul
          aria-label="Suggestions"
          onKeyDown={e => { if (e.key === 'Escape') { e.preventDefault(); close(); } }}
          className="absolute z-50 left-0 right-0 top-full mt-0.5 rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] shadow-lg max-h-48 overflow-y-auto">
          {filtered.map(s => (
            <li key={s}>
              <button
                type="button"
                // Keeps focus in the field on a pointer press; the choice itself is a
                // click, so Enter and Space make it too.
                onMouseDown={e => e.preventDefault()}
                onClick={() => { onChange(s); close(); }}
                className="w-full text-left px-2.5 py-1.5 font-mono text-xs text-[var(--color-text)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] truncate"
              >
                {s}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
