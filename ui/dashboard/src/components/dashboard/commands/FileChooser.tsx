/**
 * The file a check reads, chosen on this machine. The browser gives its bytes and its
 * name, never its path.
 */
import { useRef } from 'react';
import { Button } from '../../ui/primitives';

export default function FileChooser({
  id,
  label,
  chosen,
  onChoose,
}: {
  id: string;
  /** The label of the form field, which names the chooser. */
  label: string;
  chosen: boolean;
  onChoose: (file: File | null) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-2">
      <input
        ref={input}
        id={id}
        type="file"
        aria-label={`File to send for ${label}`}
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (file) onChoose(file);
        }}
        className="max-w-full text-xs text-[var(--color-text-muted)]"
      />
      {chosen && (
        <Button
          size="sm"
          variant="secondary"
          aria-label={`Remove the file of ${label}`}
          onClick={() => {
            // Cleared, so that choosing the same file again is a change.
            if (input.current) input.current.value = '';
            onChoose(null);
          }}
        >
          Remove file
        </Button>
      )}
    </div>
  );
}
