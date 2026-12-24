package spool

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// A DLQ write cut short (full disk, crash) leaves a line without a newline. The next event
// was appended to it: DLQ.Write reported success, and replay saw one broken line.
func TestDLQWriteAfterATornLineKeepsTheNewEvent(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "dlq-"+time.Now().UTC().Format("2006-01-02")+".jsonl")
	require.NoError(t, os.WriteFile(path, []byte("{\"e\":1}\n{\"e\":"), 0o640))

	d, err := NewDLQ(dir)
	require.NoError(t, err)
	defer d.Close()
	require.NoError(t, d.Write([]byte(`{"e":3}`)))
	require.NoError(t, d.Write([]byte(`{"e":4}`)))

	var got []string
	require.NoError(t, d.Replay(func(ev []byte) error {
		got = append(got, string(ev))
		return nil
	}))
	assert.Equal(t, []string{`{"e":1}`, `{"e":`, `{"e":3}`, `{"e":4}`}, got)
}

func writeSegmentOf(t *testing.T, dir string, seq uint64, events ...string) {
	t.Helper()
	sw, err := newSegmentWriter(dir, seq)
	require.NoError(t, err)
	for _, ev := range events {
		require.NoError(t, sw.writeEvent([]byte(ev)))
	}
	require.NoError(t, sw.commit())
}

func drainAll(t *testing.T, s *Spool) []string {
	t.Helper()
	var got []string
	for {
		batch, err := s.ReadBatch(10)
		require.NoError(t, err)
		if len(batch) == 0 {
			return got
		}
		for _, ev := range batch {
			got = append(got, string(ev))
		}
		require.NoError(t, s.Commit(len(batch)))
	}
}

// A commit part way through a segment marked the whole segment acknowledged for the next
// process, which skipped its other events and then deleted it.
func TestReopenResumesAPartlyAcknowledgedSegment(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":1}`, `{"e":2}`, `{"e":3}`)

	s1, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	batch, err := s1.ReadBatch(1)
	require.NoError(t, err)
	require.Len(t, batch, 1)
	require.NoError(t, s1.Commit(1))

	s2, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, []string{`{"e":2}`, `{"e":3}`}, drainAll(t, s2))
}

func TestEvictionKeepsAPartlyAcknowledgedSegment(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":1}`, `{"e":2}`)

	s, err := NewSpool(dir, 1, &noopMetrics{})
	require.NoError(t, err)
	_, err = s.ReadBatch(1)
	require.NoError(t, err)
	require.NoError(t, s.Commit(1))

	require.ErrorIs(t, s.Write([]byte(`{"e":3}`)), ErrBackpressure)
	assert.Equal(t, []string{`{"e":2}`}, drainAll(t, s))
}

// A completed temp file whose sequence the checkpoint had already passed was promoted under
// that number: the reader skipped it and the next commit deleted it, never forwarded.
func TestRecoveryForwardsATempBelowTheCheckpoint(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":"orphan"}`)
	tmp := filepath.Join(dir, "00000000000000000000.77.jsonl.tmp")
	require.NoError(t, os.Rename(filepath.Join(dir, "00000000000000000000.jsonl"), tmp))
	old := time.Now().Add(-2 * tmpGrace)
	require.NoError(t, os.Chtimes(tmp, old, old))

	cp, err := LoadCheckpoint(dir)
	require.NoError(t, err)
	require.NoError(t, cp.Advance(4, 0))

	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, []string{`{"e":"orphan"}`}, drainAll(t, s))
}
