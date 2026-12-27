/**
 * A run id in a command form: picked from the runs the server lists, or typed.
 * A list that could not be read is said so, so it is not taken for "no runs".
 */
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { useRunIdSuggestions } from '../../../lib/useSuggestions';
import { SuggestInput } from '../../ui/SuggestInput';
import SuggestionsNotice from '../../ui/SuggestionsNotice';

export default function RunIdInput({ id, value, onChange, optional = false }: { id: string; value: string; onChange: (v: string) => void; optional?: boolean }) {
  // The newest runs; an older id can still be typed.
  const runs = useRunIdSuggestions(200);
  return (
    <>
      <SuggestInput
        id={id}
        value={value}
        onChange={onChange}
        suggestions={runs.values}
        placeholder={`Pick a run or type its id (${optional ? 'optional' : 'required'})`}
        className={`${FIELD_EDGE} w-full rounded bg-[var(--color-bg-raised)] px-3 py-1.5 text-sm font-mono text-[var(--color-text)] placeholder:text-[var(--color-text-faint)] focus:outline-none`}
      />
      <SuggestionsNotice what="run ids" suggestions={runs} />
    </>
  );
}
