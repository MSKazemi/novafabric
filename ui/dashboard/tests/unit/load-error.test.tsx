/**
 * LoadError: the one look of a read that failed, was refused, or left older data on screen.
 * The hooks hand most views a sentence instead of the error, so a refusal must be known by both.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import LoadError from '@/components/ui/LoadError';
import { LoadFailedNotice } from '@/components/ui/SuggestionsNotice';
import { ServeApiError } from '@/lib/api';
import { readFailureText } from '@/lib/capabilityState';
import { refusalText } from '@/lib/freshness';

const refused = new ServeApiError(403, 'scope admin required');
const absent = new ServeApiError(404, 'Not Found');

describe('LoadError names what happened', () => {
  it.each([
    ['a refusal', refused, 'Refused: the holds'],
    ['the sentence useQuery makes of a refusal', refusalText('scope admin required'), 'Refused: the holds'],
    ['the sentence readFailureText makes of a refusal', readFailureText(refused), 'Refused: the holds'],
    ['a route this server does not have', absent, 'Not available on this server: the holds'],
    ['the sentence for such a route', readFailureText(absent), 'Not available on this server: the holds'],
    ['any other failure', new Error('boom'), 'Could not load the holds'],
    ['any other sentence', 'boom', 'Could not load the holds'],
  ])('%s', (_name, error, headline) => {
    render(<LoadError what="the holds" error={error} />);
    expect(screen.getByText(headline)).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(error instanceof Error ? error.message : error);
  });

  it('says older data is stale, and what the reader still sees', () => {
    render(<LoadError stale what="the holds" error={new Error('boom')} note="The holds below may not be current." />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Stale: could not refresh the holds');
    expect(alert).toHaveTextContent('boom');
    expect(alert).toHaveTextContent('The holds below may not be current.');
  });

  it('a refused refresh reads as refused, not only as stale', () => {
    render(<LoadError stale what="the holds" error={refused} />);
    expect(screen.getByText('Refused: the holds')).toBeInTheDocument();
  });

  it('offers a retry that names what it loads, and none without a handler', () => {
    const retry = vi.fn();
    const { rerender } = render(<LoadError what="the holds" error="boom" onRetry={retry} />);
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading the holds' }));
    expect(retry).toHaveBeenCalledTimes(1);
    rerender(<LoadError what="the holds" error="boom" />);
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('LoadFailedNotice uses the same words', () => {
  it('does not call a refusal a failed load', () => {
    render(<LoadFailedNotice what="the run list" effect="Unknown, not none." error={readFailureText(refused)} retrying={false} onRetry={() => {}} />);
    expect(screen.getByTestId('load-failed')).toHaveTextContent(/^Refused: the run list \(/);
  });
});
