/**
 * Modal dialog on Radix Dialog, source owned here, our tokens.
 *
 * Radix gives the dialog role, the hidden page behind it and the focus trap. Two things are ours: the dialog takes its place in the stack of
 * `useFocusTrap`, so a dialog built on that hook and one built here close one at a
 * time; and focus goes back to the control that opened it, which Radix does only
 * for its own trigger element.
 */
import * as Radix from '@radix-ui/react-dialog';
import { clsx } from 'clsx';
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { tabbableIn, useTrapStackPlace } from './Modal';

/** Where a dialog is drawn: the end of the page. The component gallery names a box instead. */
export const DialogContainer = createContext<HTMLElement | undefined>(undefined);

export interface DialogProps {
  title: ReactNode;
  /** One or two sentences a screen reader hears after the title. */
  description?: ReactNode;
  onClose: () => void;
  /** No close by Escape or by a click beside the dialog (e.g. while a write runs). */
  locked?: boolean;
  footer?: ReactNode;
  widthClass?: string;
  children?: ReactNode;
}

export default function Dialog({
  title,
  description,
  onClose,
  locked = false,
  footer,
  widthClass = 'max-w-md',
  children,
}: DialogProps) {
  // Read during the first render, before anything in the dialog can take focus.
  const [opener] = useState(() =>
    typeof document === 'undefined' ? null : (document.activeElement as HTMLElement | null),
  );
  const container = useContext(DialogContainer);
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  const isOnTop = useTrapStackPlace(panel);

  const mayClose = () => !locked && isOnTop();

  return (
    <>
    <Radix.Root open onOpenChange={(open) => { if (!open) onClose(); }}>
      <Radix.Portal container={container}>
        {/* The overlay scrolls and the panel is centred by its margins: a panel taller than
            the window (200 % zoom) keeps its title and its buttons reachable. */}
        {/* A plain element, not Radix's overlay: that one brings a scroll lock and its weight. */}
        <div className="pointer-events-auto fixed inset-0 z-[60] m-0 flex overflow-y-auto bg-[var(--color-bg-overlay)] p-4">
          <Radix.Content
            ref={setPanel}
            aria-modal="true"
            {...(description === undefined ? { 'aria-describedby': undefined } : {})}
            className={clsx(
              'm-auto w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] shadow-[var(--shadow-2)]',
              widthClass,
            )}
            onClick={(e) => e.stopPropagation()}
            onOpenAutoFocus={(e) => {
              e.preventDefault();
              const node = e.currentTarget as HTMLElement;
              (tabbableIn(node)[0] ?? node).focus();
            }}
            // `ReturnFocus` below does this, in the same commit that closes the dialog.
            onCloseAutoFocus={(e) => e.preventDefault()}
            onEscapeKeyDown={(e) => {
              if (!mayClose()) e.preventDefault();
              // One Escape closes one dialog: the traps below listen on the window.
              if (isOnTop()) e.stopPropagation();
            }}
            onPointerDownOutside={(e) => { if (!mayClose()) e.preventDefault(); }}
          >
            <div className="px-5 py-4 border-b border-[var(--color-border)]">
              <Radix.Title className="text-sm font-semibold text-[var(--color-text)]">{title}</Radix.Title>
            </div>
            <div className="px-5 py-4 text-sm text-[var(--color-text-muted)] space-y-2">
              {description !== undefined && (
                <Radix.Description className="leading-relaxed">{description}</Radix.Description>
              )}
              {children}
            </div>
            {footer && (
              <div className="px-5 py-3 flex items-center justify-end gap-2 border-t border-[var(--color-border)]">
                {footer}
              </div>
            )}
          </Radix.Content>
        </div>
      </Radix.Portal>
    </Radix.Root>
    {/* After the dialog on purpose: React ends its focus trap first, so it cannot take focus back. */}
    <ReturnFocus to={opener} />
    </>
  );
}

/** When the dialog goes, give focus back to *to*, unless someone moved it elsewhere meanwhile. */
function ReturnFocus({ to }: { to: HTMLElement | null }) {
  useEffect(
    () => () => {
      const current = document.activeElement;
      if (!current || current === document.body) to?.focus?.();
    },
    [to],
  );
  return null;
}
