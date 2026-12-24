package spool

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// Two forwarders on one directory: the slower one wrote its older position over the
// checkpoint. The next writer numbered its events from there, below what the faster one had
// read, so they were never sent and the next start took them for acknowledged.
func TestASlowerForwarderCannotMoveTheCheckpointBack(t *testing.T) {
	dir := t.TempDir()
	for seq := uint64(0); seq < 6; seq++ {
		writeSegmentOf(t, dir, seq, `{"e":"old"}`)
	}
	slow, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	batch, err := slow.ReadBatch(2)
	require.NoError(t, err)
	require.Len(t, batch, 2)

	fast, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	require.Len(t, drainAll(t, fast), 6)

	assert.ErrorIs(t, slow.Commit(2), ErrCheckpointMoved)

	writer, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, writer.Write([]byte(`{"e":"new"}`)))
	assert.Equal(t, []string{`{"e":"new"}`}, drainAll(t, fast))
}

func TestTheCheckpointCannotMoveBackInsideASegment(t *testing.T) {
	dir := t.TempDir()
	cp, err := LoadCheckpoint(dir)
	require.NoError(t, err)
	stale, err := LoadCheckpoint(dir)
	require.NoError(t, err)

	require.NoError(t, cp.Advance(3, 20))
	require.ErrorIs(t, stale.Advance(3, 10), ErrCheckpointMoved)
	require.NoError(t, cp.Advance(3, 20), "the same position is not a move back")
	require.NoError(t, cp.Advance(4, 5))
}
