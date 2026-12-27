/** The compact forms a view uses in place of drawing its own error or empty text. */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ErrorBox } from '../../src/components/dashboard/helpers';
import EmptyState from '../../src/components/ui/EmptyState';

describe('ErrorBox beside a form and inside a row', () => {
  it.each(['compact', 'line'] as const)('%s: announces the message as written, without a prefix', (size) => {
    render(<ErrorBox size={size} message="the store is locked" id="why" />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/^the store is locked$/);
    expect(alert).toHaveAttribute('id', 'why');
  });

  it('keeps the prefix in the place of a whole view', () => {
    render(<ErrorBox message="boom" />);
    expect(screen.getByRole('alert')).toHaveTextContent('Error: boom');
  });

  it('marks a refusal as denied, not as a failure', () => {
    render(<ErrorBox size="line" message="Access refused (403): scope admin required" />);
    expect(screen.getByRole('alert').className).toContain('--color-state-denied');
  });
});

describe('EmptyState as one line', () => {
  it('shows the sentence with the empty tone and keeps the test id and role', () => {
    render(<EmptyState variant="line" message="No runs in this window." testId="none" role="note" />);
    const line = screen.getByRole('note');
    expect(line).toHaveTextContent('No runs in this window.');
    expect(line).toHaveAttribute('data-testid', 'none');
    expect(line.className).toContain('--color-state-empty');
  });
});
