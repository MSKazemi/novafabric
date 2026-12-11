package spool

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// An unreadable segment used to be skipped in memory only; the next Commit then unlinked it
// with the acknowledged segments, and so did the first Commit after a restart. A transient
// read error, or a segment in a format this reader does not know, destroyed an event that
// was never forwarded. It is now renamed aside and kept.

// setAside returns the names of the segments the reader set aside in dir.
func setAside(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	require.NoError(t, err)
	var names []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), unreadableSuffix) {
			names = append(names, e.Name())
		}
	}
	return names
}

// breakVersion rewrites a committed segment's header version byte, so the reader refuses
// it the way it would refuse a segment from a newer writer.
func breakVersion(t *testing.T, path string) []byte {
	t.Helper()
	raw, err := os.ReadFile(path)
	require.NoError(t, err)
	raw[13] = headerVersion + 1
	require.NoError(t, os.WriteFile(path, raw, 0o600))
	return raw
}

func TestAnUnreadableSegmentIsSetAsideNotDeleted(t *testing.T) {
	dir := t.TempDir()
	m := &noopMetrics{}
	s, err := NewSpool(dir, 1<<30, m)
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"a":1}`)))
	require.NoError(t, s.Write([]byte(`{"b":2}`)))
	want := breakVersion(t, filepath.Join(dir, "00000000000000000000.jsonl"))

	got := drain(t, s, 10)

	require.Len(t, got, 1)
	assert.Equal(t, `{"b":2}`, string(got[0]))
	assert.Equal(t, 1, m.dropped, "the segment that was not forwarded is still counted")
	assert.Empty(t, segmentFiles(t, dir), "the forwarded segment is reclaimed")
	kept := setAside(t, dir)
	require.Len(t, kept, 1, "the unreadable segment must survive the Commit")
	assert.True(t, strings.HasPrefix(kept[0], "00000000000000000000.jsonl."), kept[0])
	raw, err := os.ReadFile(filepath.Join(dir, kept[0]))
	require.NoError(t, err)
	assert.Equal(t, want, raw, "the set-aside file is the segment, byte for byte")
}

func TestASetAsideSegmentSurvivesARestart(t *testing.T) {
	dir := t.TempDir()
	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"a":1}`)))
	require.NoError(t, s.Write([]byte(`{"b":2}`)))
	breakVersion(t, filepath.Join(dir, "00000000000000000000.jsonl"))
	require.Len(t, drain(t, s, 10), 1)

	// A writer process commits seq 2, above the checkpoint (1), before the reader restarts.
	sw, err := newSegmentWriter(dir, 2)
	require.NoError(t, err)
	require.NoError(t, sw.writeEvent([]byte(`{"c":3}`)))
	require.NoError(t, sw.commit())

	s2, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	got := drain(t, s2, 10) // its Commit reclaims everything at or below seq 2

	require.Len(t, got, 1)
	assert.Equal(t, `{"c":3}`, string(got[0]))
	assert.Len(t, setAside(t, dir), 1, "a restarted reader must not delete the set-aside file")
}

// Decision A35: set-aside files stay inside the spool's size bound, and at most maxSetAside
// are kept; past that the oldest is deleted and logged. Its segment was counted as dropped
// when it was set aside, so the deletion is not counted again.

func TestSetAsideBytesCountTowardTheBound(t *testing.T) {
	dir := t.TempDir()
	aside := make([]byte, 4096)
	require.NoError(t, os.WriteFile(filepath.Join(dir, "00000000000000000005.jsonl.123"+unreadableSuffix), aside, 0o600))

	total, err := totalSpoolBytes(dir)
	require.NoError(t, err)
	assert.Equal(t, int64(len(aside)), total)

	s, err := NewSpool(dir, int64(len(aside)), &noopMetrics{})
	require.NoError(t, err)
	require.ErrorIs(t, s.Write([]byte(`{"a":1}`)), ErrBackpressure,
		"a spool whose budget is taken by set-aside files must refuse the write")
	assert.Empty(t, segmentFiles(t, dir))
}

func TestTheSeventeenthSetAsideRemovesTheOldestWithoutCountingItTwice(t *testing.T) {
	dir := t.TempDir()
	for i := 1; i <= maxSetAside; i++ {
		name := fmt.Sprintf("%020d.jsonl.%d%s", 100+i, i, unreadableSuffix)
		require.NoError(t, os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o600))
	}
	oldest := fmt.Sprintf("%020d.jsonl.%d%s", 101, 1, unreadableSuffix)

	m := &noopMetrics{}
	s, err := NewSpool(dir, 1<<30, m)
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"a":1}`)))
	breakVersion(t, filepath.Join(dir, "00000000000000000000.jsonl"))
	require.Empty(t, drain(t, s, 10))

	kept := setAside(t, dir)
	assert.Len(t, kept, maxSetAside)
	assert.NotContains(t, kept, oldest, "the oldest set-aside file goes first")
	assert.Contains(t, kept, fmt.Sprintf("%020d.jsonl.%d%s", 102, 2, unreadableSuffix))
	newest := false
	for _, name := range kept {
		newest = newest || strings.HasPrefix(name, "00000000000000000000.jsonl.")
	}
	assert.True(t, newest, "the segment just set aside is kept")
	assert.Equal(t, 1, m.dropped,
		"one per segment: it was counted when set aside, and deleting an older set-aside file is not counted again")
}

func TestAWriterReusingTheFreedNameIsStillRead(t *testing.T) {
	dir := t.TempDir()
	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"a":1}`)))
	require.Len(t, drain(t, s, 10), 1) // acknowledges seq 0
	require.NoError(t, s.Write([]byte(`{"b":2}`)))
	breakVersion(t, filepath.Join(dir, "00000000000000000001.jsonl"))
	require.Empty(t, drain(t, s, 10))
	require.Len(t, setAside(t, dir), 1)

	// Another process picks one above the checkpoint and every committed segment:
	// seq 1 again, now that its name is free.
	sw, err := newSegmentWriter(dir, 1)
	require.NoError(t, err)
	require.NoError(t, sw.writeEvent([]byte(`{"c":3}`)))
	require.NoError(t, sw.commit())

	got := drain(t, s, 10)
	require.Len(t, got, 1, "a segment at the set-aside sequence must still be read")
	assert.Equal(t, `{"c":3}`, string(got[0]))
}
