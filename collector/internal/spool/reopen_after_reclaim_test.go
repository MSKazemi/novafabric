package spool

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// Once every segment is forwarded and removed, only the checkpoint remembers how
// far the sequence numbers went. A writer that starts again at zero writes below
// it: the reader skips the event and eviction deletes it as forwarded.
func TestAWriterReopenedAfterReclaimIsStillForwarded(t *testing.T) {
	dir := t.TempDir()
	first, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	for range 3 {
		require.NoError(t, first.Write([]byte(`{"n":"old"}`)))
	}
	batch, err := first.ReadBatch(10)
	require.NoError(t, err)
	require.NoError(t, first.Commit(len(batch)))
	require.Empty(t, segmentFiles(t, dir), "control: nothing left to number from")

	second, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, second.Write([]byte(`{"n":"new"}`)))

	reader, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	got, err := reader.ReadBatch(10)
	require.NoError(t, err)
	assert.Equal(t, [][]byte{[]byte(`{"n":"new"}`)}, got)
}
