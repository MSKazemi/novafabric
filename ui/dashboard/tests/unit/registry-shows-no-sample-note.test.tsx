/**
 * A user's asset may carry the same name and version as the showcase's sample
 * prompt. The registry must not give it the sample's story: no eval failure that
 * the server never reported, and no special place in the list.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import RegistryBrowser from '@/components/registry/RegistryBrowser';
import ShowcaseRegistry from '@/components/showcase/ShowcaseRegistry';
import type { AssetRecord } from '@/lib/fixtures';

const asset = (name: string, version: string) =>
  ({ name, version, asset_type: 'prompt', status: 'development', spec: {} }) as unknown as AssetRecord;

const STORY = /edge-case-coverage|Why is this still in development/;

describe('registry browser', () => {
  it('opens the first asset, not one named like the showcase sample', () => {
    const seen: string[] = [];
    render(
      <RegistryBrowser
        assets={[asset('billing-prompt', '1.0.0'), asset('code-review-prompt', '0.2.0')]}
        evalResults={[]}
        onSelectionChange={(name, version) => seen.push(`${name}@${version}`)}
      />,
    );
    expect(seen).toEqual(['billing-prompt@1.0.0']);
  });

  it('tells no eval story about an asset of the same name', () => {
    render(<RegistryBrowser assets={[asset('code-review-prompt', '0.2.0')]} evalResults={[]} />);
    expect(screen.queryByText(STORY)).toBeNull();
  });

  it('still tells it on the showcase page, which opens the sample prompt', () => {
    render(<ShowcaseRegistry />);
    expect(screen.getByText('Why is this still in development?')).toBeInTheDocument();
  });
});
