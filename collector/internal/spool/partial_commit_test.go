package spool

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// A batch may be acknowledged a few events at a time. At every step a reopened spool must
// read exactly the events not acknowledged yet, also inside a segment of several events.
func TestCommitOfPartOfABatchAcknowledgesOnlyThoseEvents(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":0}`)
	writeSegmentOf(t, dir, 1, `{"e":1}`, `{"e":2}`, `{"e":3}`)
	writeSegmentOf(t, dir, 2) // no event: acknowledged with the one before it
	writeSegmentOf(t, dir, 3, `{"e":4}`)
	all := []string{`{"e":0}`, `{"e":1}`, `{"e":2}`, `{"e":3}`, `{"e":4}`}
	files := []int{4, 3, 3, 3, 1, 0} // segments left after 0..5 acknowledged events

	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	batch, err := s.ReadBatch(10)
	require.NoError(t, err)
	require.Len(t, batch, len(all))
	for acked := 0; acked <= len(all); acked++ {
		assert.Len(t, segmentFiles(t, dir), files[acked], "after %d events", acked)
		next, err := NewSpool(dir, 1<<20, &noopMetrics{})
		require.NoError(t, err)
		rest, err := next.ReadBatch(10)
		require.NoError(t, err)
		var got []string
		for _, ev := range rest {
			got = append(got, string(ev))
		}
		assert.Equal(t, append([]string(nil), all[acked:]...), got, "after %d events", acked)
		require.NoError(t, s.Commit(1))
	}
}

func TestCommitWithoutAReadBatchChangesNothing(t *testing.T) {
	s, err := NewSpool(t.TempDir(), 1<<20, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, s.Commit(1))
	assert.False(t, s.checkpoint.HasAcked())
}
