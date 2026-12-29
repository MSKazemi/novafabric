/** The states of `src/components/ui/primitives/`. Keys are file names; see docs/developer-guide.md. */
import { useState } from 'react';
import {
  Badge, Button, Card, Drawer, Field, Icon, Input, Modal, SegmentedControl, Select, StatusPill, Textarea, Toolbar, Tooltip,
  type BadgeTone, type ButtonSize, type ButtonVariant, type IconName, type Segment,
} from '../../src/components/ui/primitives';
import Dialog from '../../src/components/ui/primitives/Dialog';
import StatusMark, { type StatusTone } from '../../src/components/ui/primitives/StatusMark';
import ToggleButton from '../../src/components/ui/primitives/ToggleButton';
import { each, noop, type GalleryStates } from './state';

const BADGES: Record<BadgeTone, string> = {
  neutral: 'optional', accent: 'selected', success: 'passed', danger: 'failed', pending: 'approx', info: 'derived',
};

const BUTTONS: Record<ButtonVariant, string> = {
  primary: 'Verify bundle', secondary: 'Refresh', danger: 'Delete capsule', ghost: 'Cancel',
};
const SIZES: Record<ButtonSize, string> = { sm: 'Load more', md: 'Load more' };

const TONES: Record<StatusTone, string> = { success: 'success', failure: 'failed', pending: 'running', neutral: 'archived' };

const ICONS: Record<IconName, true> = {
  home: true, analytics: true, runs: true, diff: true, registry: true, governance: true, eval: true, risk: true,
  lineage: true, kg: true, cost: true, schema: true, evidence: true, audit: true, holds: true, policy: true, seal: true,
  spine: true, compliance: true, incidents: true, capture: true, infra: true, storage: true, ops: true, alerts: true,
  admin: true, commands: true, reports: true, export: true, dashboards: true, search: true, settings: true, close: true,
  check: true, copy: true, spinner: true, warning: true, external: true, 'chevron-down': true, 'chevron-left': true,
  'chevron-right': true, collapse: true, expand: true, filters: true, disconnect: true, topology: true,
  'area-overview': true, 'area-trust': true, 'area-operations': true, 'area-advanced': true,
};

const VIEWS: Segment[] = [
  { value: 'trace', label: 'Trace' },
  { value: 'files', label: 'Files' },
  { value: 'integrity', label: 'Integrity' },
];
const COUNTED: Segment[] = VIEWS.map((s, i) => ({ ...s, meta: (i + 1) * 4 }));
const MANY: Segment[] = Array.from({ length: 14 }, (_, i) => ({ value: `s${i}`, label: `Section ${i + 1}` }));

function Segments({ segments, radio }: { segments: Segment[]; radio?: boolean }) {
  const [value, setValue] = useState(segments[0]!.value);
  return <SegmentedControl aria-label="Example" segments={segments} value={value} onChange={setValue} radio={radio} />;
}

const options = <><option>All statuses</option><option>success</option><option>failed</option></>;

export const PRIMITIVES: Record<string, GalleryStates> = {
  'primitives/Badge.tsx': {
    ...each(BADGES, (tone, text) => ({ show: <Badge tone={tone}>{text}</Badge> })),
    'with a dot': { show: <Badge tone="success" dot>passed</Badge> },
  },
  'primitives/Button.tsx': {
    ...each(BUTTONS, (variant, text) => ({
      show: (
        <Toolbar>
          <Button variant={variant}>{text}</Button>
          <Button variant={variant} icon="runs">{text}</Button>
          <Button variant={variant} disabled>{text}</Button>
          <Button variant={variant} pending>{text}</Button>
        </Toolbar>
      ),
    })),
    ...each(SIZES, (size, text) => ({ show: <Button size={size}>{text}</Button> })),
  },
  'primitives/Card.tsx': {
    'body only': { show: <Card>Three runs share this input.</Card> },
    'title, count, action, footer': {
      show: (
        <Card title="Recent runs" meta="3" actions={<Button size="sm">Refresh</Button>} footer="Newest first">
          Three runs share this input.
        </Card>
      ),
    },
    'can be folded, open': { show: <Card title="Recent runs" collapsible>Three runs share this input.</Card> },
    'can be folded, folded': { show: <Card title="Recent runs" collapsible defaultCollapsed>Not shown.</Card> },
    'flush body': { show: <Card title="Recent runs" flush>The content reaches the edge.</Card> },
  },
  'primitives/Dialog.tsx': {
    'title, description and buttons': {
      stage: 260,
      show: (
        <Dialog title="Rebuild the index?" description="Reads stay available." onClose={noop} footer={<Button variant="primary">Rebuild index</Button>}>
          The index is built from the capsules.
        </Dialog>
      ),
    },
    'locked: Escape and the backdrop do not close it': {
      stage: 260,
      show: <Dialog title="Rebuild the index?" locked onClose={noop} footer={<Button pending>Working…</Button>}>Writing.</Dialog>,
    },
  },
  'primitives/Drawer.tsx': {
    open: {
      stage: 260,
      show: <Drawer title="Run details" onClose={noop} widthClass="max-w-xs">The panel stands at the right edge.</Drawer>,
    },
    'more than fits': {
      stage: 260,
      show: (
        <Drawer title="A long title that does not fit in the head of the drawer" onClose={noop} widthClass="max-w-xs">
          {Array.from({ length: 20 }, (_, i) => <p key={i}>Line {i + 1}</p>)}
        </Drawer>
      ),
    },
  },
  'primitives/Field.tsx': {
    plain: { show: <Field label="Run id">{({ id }) => <Input id={id} />}</Field> },
    'required, with a description': {
      show: (
        <Field label="Reason" required description="Written to the audit log.">
          {({ id, describedBy }) => <Input id={id} aria-describedby={describedBy} />}
        </Field>
      ),
    },
    'with an error': {
      show: (
        <Field label="Reason" required error="Give a reason.">
          {({ id, describedBy }) => <Input id={id} aria-describedby={describedBy} invalid />}
        </Field>
      ),
    },
  },
  'primitives/Icon.tsx': {
    'every name': {
      wide: true,
      show: (
        <ul className="gallery-icons">
          {(Object.keys(ICONS) as IconName[]).map((name) => <li key={name}><Icon name={name} size={16} />{name}</li>)}
        </ul>
      ),
    },
    '12, 14, 16 and 24 px': {
      show: <Toolbar>{[12, 14, 16, 24].map((size) => <Icon key={size} name="seal" size={size} />)}</Toolbar>,
    },
  },
  'primitives/Input.tsx': {
    empty: { show: <Input aria-label="Run id" placeholder="Run id" /> },
    filled: { show: <Input aria-label="Run id" defaultValue="run-20260102-090000-0001" /> },
    invalid: { show: <Input aria-label="Run id" defaultValue="not a run id" invalid /> },
    disabled: { show: <Input aria-label="Run id" defaultValue="run-20260102-090000-0001" disabled /> },
  },
  'primitives/Modal.tsx': {
    'title and buttons': {
      stage: 260,
      show: (
        <Modal title="Export evidence" onClose={noop} footer={<Button variant="primary">Export bundle</Button>}>
          The bundle holds the capsule and its seal.
        </Modal>
      ),
    },
    'body only': { stage: 260, show: <Modal onClose={noop}>No title and no buttons.</Modal> },
    'locked: Escape and the backdrop do not close it': {
      stage: 260,
      show: <Modal title="Export evidence" locked onClose={noop} footer={<Button pending>Working…</Button>}>Writing the bundle.</Modal>,
    },
  },
  'primitives/SegmentedControl.tsx': {
    'tab list': { show: <Segments segments={VIEWS} /> },
    'radio group': { show: <Segments segments={VIEWS} radio /> },
    'with counts': { show: <Segments segments={COUNTED} /> },
    'more than fits: scrolls sideways': { show: <Segments segments={MANY} /> },
  },
  'primitives/Select.tsx': {
    plain: { show: <Select aria-label="Status">{options}</Select> },
    invalid: { show: <Select aria-label="Status" invalid>{options}</Select> },
    disabled: { show: <Select aria-label="Status" disabled>{options}</Select> },
  },
  'primitives/StatusMark.tsx': {
    ...each(TONES, (tone) => ({ show: <StatusMark tone={tone} label={tone} /> })),
    '16 px': { show: <StatusMark tone="success" label="success" size={16} /> },
  },
  'primitives/StatusPill.tsx': {
    ...each(TONES, (_tone, status) => ({
      show: <Toolbar><StatusPill status={status} /><StatusPill status={status} variant="dot" /></Toolbar>,
    })),
    'no status recorded': { show: <Toolbar><StatusPill status={null} /><StatusPill status={null} variant="dot" /></Toolbar> },
  },
  'primitives/Textarea.tsx': {
    empty: { show: <Textarea aria-label="Reason" placeholder="Why is this needed?" /> },
    filled: { show: <Textarea aria-label="Reason" defaultValue={'Asked for by the auditor.\nSecond line.'} /> },
    invalid: { show: <Textarea aria-label="Reason" defaultValue="?" invalid /> },
    disabled: { show: <Textarea aria-label="Reason" defaultValue="Asked for by the auditor." disabled /> },
  },
  'primitives/ToggleButton.tsx': {
    off: { show: <ToggleButton pressed={false}>7d</ToggleButton> },
    on: { show: <ToggleButton pressed>7d</ToggleButton> },
    'on, disabled': { show: <ToggleButton pressed disabled>7d</ToggleButton> },
  },
  'primitives/Toolbar.tsx': {
    plain: { show: <Toolbar><Button>Refresh</Button><Button>Export</Button></Toolbar> },
    'with an end group': { show: <Toolbar end={<Badge>12 runs</Badge>}><Button>Refresh</Button></Toolbar> },
  },
  'primitives/Tooltip.tsx': {
    'at rest: point at it or tab to it': { show: <Tooltip label="Reads the list again"><Button>Refresh</Button></Tooltip> },
    // The tip answers to :hover and :focus-within only; gallery.css opens these two.
    'open, above': { show: <div className="gallery-tip"><Tooltip label="Reads the list again"><Button>Refresh</Button></Tooltip></div> },
    'open, below': {
      show: <div className="gallery-tip"><Tooltip label="Reads the list again" side="bottom"><Button>Refresh</Button></Tooltip></div>,
    },
  },
};
