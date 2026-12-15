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

// Set-aside files stay inside the spool's size bound, and the bound is what limits them:
// none is ever deleted, because each holds events the destination never stored.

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

func TestSetAsideFilesAreNeverDeleted(t *testing.T) {
	dir := t.TempDir()
	m := &noopMetrics{}
	s, err := NewSpool(dir, 1<<30, m)
	require.NoError(t, err)
	const segments = 40
	for i := 0; i < segments; i++ {
		require.NoError(t, s.Write([]byte(`{"a":1}`)))
		breakVersion(t, filepath.Join(dir, fmt.Sprintf("%020d.jsonl", i)))
	}
	require.NoError(t, s.Write([]byte(`{"b":2}`)))

	require.Len(t, drain(t, s, 100), 1)

	assert.Len(t, setAside(t, dir), segments)
	assert.Equal(t, segments, m.dropped)
}

// A segment the reader cannot open or read (permissions, a failing disk) is not a bad
// segment. Nothing is renamed or skipped: the drain stops, loudly, until it can be read.
func TestAReadFailureStopsTheDrainAndKeepsTheSegment(t *testing.T) {
	for name, breakIt := range map[string]func(t *testing.T, path string) (mend func()){
		"no permission": func(t *testing.T, path string) func() {
			if os.Geteuid() == 0 {
				t.Skip("root reads a file whatever its mode")
			}
			require.NoError(t, os.Chmod(path, 0))
			return func() { require.NoError(t, os.Chmod(path, 0o600)) }
		},
		"read error": func(t *testing.T, path string) func() {
			// Opening a directory works and reading it does not, for root too.
			require.NoError(t, os.Rename(path, path+".saved"))
			require.NoError(t, os.Mkdir(path, 0o700))
			return func() {
				require.NoError(t, os.Remove(path))
				require.NoError(t, os.Rename(path+".saved", path))
			}
		},
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			m := &noopMetrics{}
			s, err := NewSpool(dir, 1<<30, m)
			require.NoError(t, err)
			for _, event := range []string{`{"a":1}`, `{"b":2}`, `{"c":3}`} {
				require.NoError(t, s.Write([]byte(event)))
			}
			mend := breakIt(t, filepath.Join(dir, "00000000000000000001.jsonl"))

			got, err := s.ReadBatch(10)
			require.NoError(t, err, "what comes before the segment is still delivered")
			require.Len(t, got, 1)
			require.NoError(t, s.Commit(len(got)))
			for i := 0; i < 2; i++ {
				got, err = s.ReadBatch(10)
				require.Error(t, err)
				require.Empty(t, got)
				require.NoError(t, s.Commit(len(got)))
			}
			assert.Empty(t, setAside(t, dir))
			assert.Zero(t, m.dropped)

			mend()
			got, err = s.ReadBatch(10)
			require.NoError(t, err)
			require.Len(t, got, 2)
			assert.Equal(t, `{"b":2}`, string(got[0]))
		})
	}
}

// If the bad segment cannot be renamed, it must not be skipped in memory: the next Commit
// of a later segment would delete it.
func TestASegmentThatCannotBeSetAsideStopsTheDrain(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root renames in a read-only directory")
	}
	dir := t.TempDir()
	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"a":1}`)))
	require.NoError(t, s.Write([]byte(`{"b":2}`)))
	bad := filepath.Join(dir, "00000000000000000000.jsonl")
	breakVersion(t, bad)
	require.NoError(t, os.Chmod(dir, 0o500))
	t.Cleanup(func() { _ = os.Chmod(dir, 0o700) })

	got, err := s.ReadBatch(10)

	require.Error(t, err)
	assert.Empty(t, got)
	assert.FileExists(t, bad)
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
