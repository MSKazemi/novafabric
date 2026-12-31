// Small modules that several views import, built into one chunk: a file each costs
// more of the bundle budget than their code does. Listed by name, not by a size
// rule, so the group never pulls a large dependency into what the views load.
// None of them is part of what the dashboard loads before a view is opened.
export const SHARED_MODULES = [
  'components/dashboard/AggregateRefusal.tsx',
  'components/dashboard/ConfirmDialog.tsx',
  'components/dashboard/PanelScaffold.tsx',
  'components/dashboard/tabs/ResultCard.tsx',
  'components/dashboard/tabs/runs/UnsealedBadge.tsx',
  'components/dashboard/triage/StateBadge.tsx',
  'components/dashboard/trust/ScanCoverage.tsx',
  'lib/askWhenFree.ts',
  'lib/authedFetch.ts',
  'lib/boundedList.ts',
  'lib/chartFormat.ts',
  'lib/commandOnly.ts',
  'lib/manifestChain.ts',
  'lib/metricLimits.ts',
  'lib/queryFailure.ts',
  'lib/redactionRefusal.ts',
  'lib/useChartWidth.ts',
  'lib/useOutage.ts',
  'lib/useQuery.ts',
  'lib/useSuggestions.ts',
];

const anyOf = SHARED_MODULES.map((m) => m.replaceAll('.', '\\.').replaceAll('/', '[\\\\/]')).join('|');

/** The rule for Rolldown's `codeSplitting.groups`. */
export const SHARED_CHUNK = { name: 'shared', test: new RegExp(`[\\\\/]src[\\\\/](?:${anyOf})$`) };
