package spool

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestSetAsideEventKeepsOneCountedFilePerEvent(t *testing.T) {
	dir := t.TempDir()
	m := &noopMetrics{}
	s, err := NewSpool(dir, 1<<30, m)
	require.NoError(t, err)

	path, err := s.SetAsideEvent([]byte(`{"a":1}`))
	require.NoError(t, err)
	again, err := s.SetAsideEvent([]byte(`{"a":1}`))
	require.NoError(t, err)
	other, err := s.SetAsideEvent([]byte(`{"a":2}`))
	require.NoError(t, err)

	assert.Equal(t, path, again, "set aside again after a crash: still one file")
	assert.NotEqual(t, path, other)
	n, err := SetAsideSegments(dir, 0)
	require.NoError(t, err)
	assert.Equal(t, 2, n)
	total, err := totalSpoolBytes(dir)
	require.NoError(t, err)
	assert.Equal(t, 2*SegmentBytes([]byte(`{"a":1}`)), total, "it counts toward the size bound")
	assert.Equal(t, 3, m.dropped)
	assert.Empty(t, segmentFiles(t, dir), "it is not a segment")

	// It is a segment by content, so it can be moved into an empty spool and sent.
	resend := t.TempDir()
	require.NoError(t, os.Rename(path, filepath.Join(resend, "00000000000000000000.jsonl")))
	s2, err := NewSpool(resend, 1<<30, m)
	require.NoError(t, err)
	got, err := s2.ReadBatch(5)
	require.NoError(t, err)
	assert.Equal(t, [][]byte{[]byte(`{"a":1}`)}, got)
}
