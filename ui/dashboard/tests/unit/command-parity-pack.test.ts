// @vitest-environment node
// The dashboard reads a packed copy of commandParity.json (scripts/command-parity.mjs).
import { describe, expect, it } from 'vitest';
import packed from 'virtual:command-parity';
import parity from '@/components/dashboard/commands/commandParity.json';
import { packCommandParity } from '../../scripts/command-parity.mjs';

type Entry = { status: string; tab?: string; reason?: string; api?: string; limited?: string };

describe('the packed command table', () => {
  it('holds every command of commandParity.json, without what no screen reads', () => {
    const want = Object.fromEntries(
      Object.entries(parity as Record<string, Entry>).map(([command, { api: _api, limited: _limited, ...entry }]) => [command, entry]),
    );
    expect(Object.keys(packed)).toHaveLength(Object.keys(want).length);
    expect(packed).toEqual(want);
  });

  it('refuses what it would otherwise lose', () => {
    expect(() => packCommandParity({ 'nova x': { status: 'cli-only', note: 'n' } })).toThrow(/note/);
    expect(() => packCommandParity({ 'other x': { status: 'cli-only' } })).toThrow(/other x/);
    expect(() => packCommandParity({ 'nova a|b': { status: 'cli-only' } })).toThrow(/a\|b/);
  });
});
