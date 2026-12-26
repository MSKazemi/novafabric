/**
 * A free-text field with a list of suggestions in a popover (the ARIA 1.2
 * combobox pattern). Focus never leaves the field: the list is read through
 * `aria-activedescendant`, so closing it or taking an option has no focus to
 * restore. The caller owns the value and decides which options fit it.
 *
 * Radix Popover positions the list. Deliberately no portal: inside a modal
 * dialog, a list outside the dialog's subtree is hidden from a screen reader.
 */
import * as Popover from '@radix-ui/react-popover';
import { useEffect, useId, useState, type InputHTMLAttributes, type ReactNode } from 'react';
import { clsx } from 'clsx';

export interface ComboboxProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange' | 'role'> {
  value: string;
  onValueChange: (value: string) => void;
  /** Already filtered and bounded: what the list shows. */
  options: string[];
  /** An option was taken (pointer, or Enter on the highlighted one). */
  onPick: (option: string) => void;
  /** Enter with no option highlighted. The key still reaches a surrounding form. */
  onEnter?: () => void;
  listLabel: string;
  /** The result count, spoken while the field is being used. '' says nothing. */
  announcement: string;
  /** Said under the options, e.g. that they are only part of what exists. */
  listNote?: ReactNode;
}

export default function Combobox({
  value, onValueChange, options, onPick, onEnter, listLabel, announcement, listNote,
  className, id, onFocus, onBlur, onKeyDown, ...rest
}: ComboboxProps) {
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(-1);
  const listId = useId();
  const show = open && options.length > 0;
  // Options can be replaced while the list is open; a stale index names nothing.
  const active = show && highlight < options.length ? highlight : -1;
  const optionId = (i: number) => `${listId}-option-${i}`;

  useEffect(() => {
    if (active >= 0) document.getElementById(`${listId}-option-${active}`)?.scrollIntoView?.({ block: 'nearest' });
  }, [active, listId]);

  const close = () => {
    setOpen(false);
    setHighlight(-1);
  };
  const take = (option: string) => {
    close();
    onPick(option);
  };

  return (
    <Popover.Root open={show}>
      <Popover.Anchor asChild>
        <input
          type="text"
          autoComplete="off"
          {...rest}
          id={id}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={show}
          aria-controls={show ? listId : undefined}
          aria-activedescendant={active >= 0 ? optionId(active) : undefined}
          value={value}
          className={className}
          onChange={e => { onValueChange(e.target.value); setOpen(true); setHighlight(-1); }}
          onFocus={e => { onFocus?.(e); setOpen(true); }}
          onBlur={e => { onBlur?.(e); close(); }}
          onKeyDown={e => {
            onKeyDown?.(e);
            // An input method composing a character owns these keys.
            if (e.nativeEvent.isComposing) return;
            const count = options.length;
            if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && count > 0) {
              e.preventDefault();
              setOpen(true);
              if (e.key === 'ArrowDown') setHighlight(active + 1 >= count ? 0 : active + 1);
              else setHighlight(active <= 0 ? count - 1 : active - 1);
            } else if (e.key === 'Enter') {
              if (active >= 0) {
                e.preventDefault();
                take(options[active]!);
              } else {
                close();
                onEnter?.();
              }
            } else if (e.key === 'Escape' && show) {
              // One Escape closes the list only, not the dialog or panel around it.
              e.preventDefault();
              e.stopPropagation();
              close();
            }
          }}
        />
      </Popover.Anchor>
      {/* Present before it has text, or the first count is not spoken. */}
      <span className="sr-only" aria-live="polite" data-testid="combobox-count">
        {open ? announcement : ''}
      </span>
      <Popover.Content
        asChild
        align="start"
        sideOffset={2}
        // The field keeps focus, and only the field opens and closes the list.
        onOpenAutoFocus={e => e.preventDefault()}
        onCloseAutoFocus={e => e.preventDefault()}
        onEscapeKeyDown={e => e.preventDefault()}
        onInteractOutside={e => e.preventDefault()}
      >
        <ul
          id={listId}
          role="listbox"
          aria-label={listLabel}
          // A press on the list (an option or its scrollbar) must not blur the field.
          onMouseDown={e => e.preventDefault()}
          className="z-50 w-[var(--radix-popper-anchor-width)] max-h-[min(14rem,var(--radix-popper-available-height))] overflow-y-auto rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] shadow-lg text-xs font-mono"
        >
          {options.map((option, i) => (
            <li
              key={option}
              id={optionId(i)}
              role="option"
              aria-selected={i === active}
              onClick={() => take(option)}
              className={clsx(
                'px-2.5 py-1.5 cursor-pointer truncate',
                i === active
                  ? 'bg-[var(--color-accent)] text-[var(--color-accent-fg)]'
                  : 'text-[var(--color-text)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)]',
              )}
            >
              {option}
            </li>
          ))}
          {listNote && (
            <li role="presentation" className="px-2.5 py-1 text-2xs text-[var(--color-text-faint)] border-t border-[var(--color-border)]">
              {listNote}
            </li>
          )}
        </ul>
      </Popover.Content>
    </Popover.Root>
  );
}
