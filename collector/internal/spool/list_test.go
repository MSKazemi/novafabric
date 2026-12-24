package spool

import (
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// More entries than one batch, so that the batches' seams are in the test.
func TestEveryEntryIsListedOnceUpToTheLimit(t *testing.T) {
	dir := t.TempDir()
	const files = 2*listBatch + 7
	for i := range files {
		require.NoError(t, os.WriteFile(filepath.Join(dir, fmt.Sprint(i)), nil, 0o600))
	}
	for _, limit := range []int{0, files} {
		seen := map[string]int{}
		require.NoError(t, eachEntry(dir, limit, func(e fs.DirEntry) { seen[e.Name()]++ }))
		assert.Len(t, seen, files)
		for name, n := range seen {
			assert.Equal(t, 1, n, name)
		}
	}
	calls := 0
	err := eachEntry(dir, files-1, func(fs.DirEntry) { calls++ })
	require.ErrorIs(t, err, ErrTooManyFiles)
	assert.Equal(t, files-1, calls)
	assert.ErrorIs(t, eachEntry(filepath.Join(dir, "none"), 0, nil), fs.ErrNotExist)
}

// Nothing is read, renamed or removed in a directory that holds too much: the events that were
// not listed may come before those that were.
func TestADirectoryWithTooManyFilesIsLeftAsItIs(t *testing.T) {
	dir := t.TempDir()
	s, err := NewSpool(dir, 1<<20, nil)
	require.NoError(t, err)
	for i := range 5 {
		require.NoError(t, s.Write([]byte(fmt.Sprintf(`{"n":%d}`, i))))
	}
	_, err = NewSpool(dir, 1<<20, nil, WithMaxFiles(4))
	require.ErrorIs(t, err, ErrTooManyFiles)
	_, err = SetAsideSegments(dir, 4)
	require.ErrorIs(t, err, ErrTooManyFiles)
	_, err = UncommittedEvents(dir, 4)
	require.ErrorIs(t, err, ErrTooManyFiles)
	entries, err := os.ReadDir(dir)
	require.NoError(t, err)
	assert.Len(t, entries, 5)

	reader, err := NewSpool(dir, 1<<20, nil, WithMaxFiles(5))
	require.NoError(t, err)
	events, err := reader.ReadBatch(10)
	require.NoError(t, err)
	assert.Len(t, events, 5)
}

// A reader without a metrics sink, as the forwarder's, does not need one.
func TestASpoolWithoutMetricsReadsAndCommits(t *testing.T) {
	dir := t.TempDir()
	s, err := NewSpool(dir, 200, nil)
	require.NoError(t, err)
	for i := range 20 { // over the bound: acknowledged segments are evicted, too
		require.NoError(t, s.Write([]byte(fmt.Sprintf(`{"n":%d}`, i))))
		events, err := s.ReadBatch(1)
		require.NoError(t, err)
		require.Len(t, events, 1)
		require.NoError(t, s.Commit(1))
	}
}
