import { clsx } from 'clsx';
import Combobox from './Combobox';

interface SuggestInputProps extends Omit<React.InputHTMLAttributes<HTMLInputElement>, 'onChange' | 'onKeyDown' | 'role'> {
  value: string;
  onChange: (v: string) => void;
  suggestions: string[];
  /** Called when the user presses Enter and no suggestion is highlighted. */
  onEnter?: () => void;
}

const MAX_SHOWN = 8;

/** Text input with up to 8 live-filtered suggestions (the first ones while empty). */
export function SuggestInput({ value, onChange, suggestions, onEnter, className, ...rest }: SuggestInputProps) {
  const q = value.trim().toLowerCase();
  const matching = q ? suggestions.filter(s => s.toLowerCase().includes(q)) : suggestions;
  const shown = matching.slice(0, MAX_SHOWN);
  const noun = matching.length === 1 ? 'suggestion' : 'suggestions';

  // No suggestions to search (not read yet, or the read failed) is not "no match".
  let announcement = '';
  if (matching.length > shown.length) announcement = `Showing ${shown.length} of ${matching.length} ${noun}. Type to narrow.`;
  else if (matching.length > 0) announcement = `${matching.length} ${noun}`;
  else if (suggestions.length > 0) announcement = 'No suggestions match.';

  return (
    <div className="relative min-w-0">
      <Combobox
        {...rest}
        value={value}
        onValueChange={onChange}
        options={shown}
        onPick={onChange}
        onEnter={onEnter}
        listLabel="Suggestions"
        announcement={announcement}
        // An input is 20 characters wide by default, whatever room its column has.
        className={clsx('max-w-full', className)}
      />
    </div>
  );
}
