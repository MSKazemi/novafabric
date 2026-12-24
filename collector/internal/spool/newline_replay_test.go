package spool

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestSpoolWriteRefusesAnEmbeddedNewline(t *testing.T) {
	s, err := NewSpool(t.TempDir(), 1<<20, &noopMetrics{})
	require.NoError(t, err)

	require.ErrorIs(t, s.Write([]byte("{\"a\":\n1}")), ErrEmbeddedNewline)
	require.ErrorIs(t, s.Write([]byte("{}\n\n")), ErrEmbeddedNewline)

	got, err := s.ReadBatch(10)
	require.NoError(t, err)
	assert.Empty(t, got, "a refused event must not be spooled")
}

func TestSpoolWriteAcceptsOneTrailingNewline(t *testing.T) {
	s, err := NewSpool(t.TempDir(), 1<<20, &noopMetrics{})
	require.NoError(t, err)

	require.NoError(t, s.Write([]byte("{\"a\":1}\n")))

	got, err := s.ReadBatch(10)
	require.NoError(t, err)
	require.Len(t, got, 1)
	assert.Equal(t, `{"a":1}`, string(got[0]))
}

func TestDLQReplayReportsASkippedFileAndReplaysTheRest(t *testing.T) {
	dir := t.TempDir()
	d, err := NewDLQ(dir)
	require.NoError(t, err)
	// A dangling symlink cannot be opened, even by root; it sorts before the good file.
	bad := filepath.Join(dir, "dlq-0000-00-00.jsonl")
	require.NoError(t, os.Symlink(filepath.Join(dir, "missing", "file"), bad))
	require.NoError(t, d.Write([]byte(`{"e":1}`)))
	defer d.Close()

	var got []string
	err = d.Replay(func(b []byte) error { got = append(got, string(b)); return nil })

	require.ErrorIs(t, err, os.ErrNotExist)
	assert.ErrorContains(t, err, bad)
	assert.Equal(t, []string{`{"e":1}`}, got)
}
