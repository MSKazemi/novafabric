/**
 * Modal confirmation gate for destructive or state-changing actions.
 *
 * Used by ActionButton (via its `confirm` prop) and directly for
 * RBAC-sensitive operations like rebuild-metadata-db and daemon control,
 * per the "safe mutations only" decision — these are never one-click.
 */
import Button from './primitives/Button';
import Dialog from './primitives/Dialog';
import OperationStatus from './OperationStatus';

interface ConfirmDialogProps {
  title: string;
  /** What the action does, in a sentence or two: read out after the title. */
  description?: React.ReactNode;
  body?: React.ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: 'default' | 'danger';
  pending?: boolean;
  /** Something the dialog asks for is still missing. */
  confirmDisabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export default function ConfirmDialog({
  title,
  description,
  body,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  tone = 'default',
  pending = false,
  confirmDisabled = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  return (
    <Dialog
      title={title}
      description={description}
      onClose={onCancel}
      locked={pending}
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={pending}>
            {cancelLabel}
          </Button>
          <Button
            variant={tone === 'danger' ? 'danger' : 'primary'}
            onClick={onConfirm}
            pending={pending}
            disabled={confirmDisabled}
          >
            {pending ? 'Working…' : confirmLabel}
          </Button>
          {/* In the footer, so it is inside the dialog and takes no space in it. */}
          <OperationStatus busy={pending} name={title.replace(/\?$/, '')} />
        </>
      }
    >
      {body}
    </Dialog>
  );
}
