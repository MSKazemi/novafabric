package spool

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The line reader dropped the \r of an event that ends in one, so the offset computed from
// the event was one byte short per event. It then pointed inside a line: the next batch
// started with a piece of the previous event, and a reopened spool took the whole segment
// for acknowledged and deleted the rest unsent.
func TestAnEventEndingInCRKeepsTheResumeOffset(t *testing.T) {
	events := []string{"{\"e\":1}\r", "{\"e\":2}\r", `{"e":3}`, "{\"e\":4}\r"}

	t.Run("same process", func(t *testing.T) {
		dir := t.TempDir()
		writeSegmentOf(t, dir, 0, events...)
		s, err := NewSpool(dir, 1<<20, &noopMetrics{})
		require.NoError(t, err)
		var got []string
		for i := 0; i < len(events); i++ {
			batch, err := s.ReadBatch(1)
			require.NoError(t, err)
			require.Len(t, batch, 1)
			got = append(got, string(batch[0]))
			require.NoError(t, s.Commit(1))
		}
		assert.Equal(t, events, got)
	})

	t.Run("reopened after each event", func(t *testing.T) {
		dir := t.TempDir()
		writeSegmentOf(t, dir, 0, events...)
		var got []string
		for i := 0; i < len(events); i++ {
			s, err := NewSpool(dir, 1<<20, &noopMetrics{})
			require.NoError(t, err)
			batch, err := s.ReadBatch(1)
			require.NoError(t, err)
			require.Len(t, batch, 1, "event %d was skipped", i)
			got = append(got, string(batch[0]))
			require.NoError(t, s.Commit(1))
		}
		assert.Equal(t, events, got)
	})
}

// An earlier version left its short offset inside a line. Reading resumes at the start of
// that line, eviction keeps the segment, and the next commit is not a move back.
func TestACheckpointInsideALineResumesAtThatLine(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, "{\"e\":1}\r", "{\"e\":2}\r", `{"e":3}`)
	cp, err := LoadCheckpoint(dir)
	require.NoError(t, err)
	require.NoError(t, cp.Advance(0, 2*int64(len(`{"e":1}`)+1))) // two events, two bytes short

	s, err := NewSpool(dir, 1, &noopMetrics{})
	require.NoError(t, err)
	require.ErrorIs(t, s.Write([]byte(`{"e":4}`)), ErrBackpressure)
	for _, want := range []string{"{\"e\":2}\r", `{"e":3}`} {
		batch, err := s.ReadBatch(1)
		require.NoError(t, err)
		require.Len(t, batch, 1)
		assert.Equal(t, want, string(batch[0]))
		require.NoError(t, s.Commit(1))
	}
	assert.Empty(t, drainAll(t, s))
}
