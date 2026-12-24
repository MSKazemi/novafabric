//go:build linux

package spool

import (
	"fmt"
	"io/fs"
	"os"
	"syscall"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// fillDisk makes every write of a checkpoint's temp file fail with ENOSPC.
func fillDisk(t *testing.T) {
	t.Helper()
	if _, err := os.Stat("/dev/full"); err != nil {
		t.Skip("needs /dev/full")
	}
	openTmpFn = func(string, int, fs.FileMode) (*os.File, error) { return os.OpenFile("/dev/full", os.O_WRONLY, 0) }
	t.Cleanup(func() { openTmpFn = OpenRegular })
}

// On a full disk the checkpoint cannot be written, so the acknowledged segments that fill
// the disk were kept, and every restart sent the same batch again.
func TestAFullDiskStillReclaimsAcknowledgedSegments(t *testing.T) {
	dir := t.TempDir()
	for seq := uint64(0); seq < 5; seq++ {
		writeSegmentOf(t, dir, seq, fmt.Sprintf(`{"e":%d}`, seq))
	}
	fillDisk(t)
	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	batch, err := s.ReadBatch(4)
	require.NoError(t, err)
	require.Len(t, batch, 4)

	require.ErrorIs(t, s.Commit(4), syscall.ENOSPC)

	// The newest acknowledged segment stays: a writer numbers its next event above the
	// segments it sees, and must not take a number the checkpoint is about to pass.
	names := segmentFiles(t, dir)
	require.Len(t, names, 2)
	again, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, uint64(5), again.seqNum)
	batch, err = again.ReadBatch(10)
	require.NoError(t, err)
	require.Len(t, batch, 2, "one event is sent again, none is skipped")
	assert.Equal(t, `{"e":3}`, string(batch[0]))
	assert.Equal(t, `{"e":4}`, string(batch[1]))
}

// Only acknowledged segments go: a partly acknowledged one, and one read but not yet
// acknowledged, hold events the destination does not have.
func TestAFullDiskKeepsUnacknowledgedEvents(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":0}`)
	writeSegmentOf(t, dir, 1, `{"e":1}`, `{"e":2}`)
	fillDisk(t)
	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	_, err = s.ReadBatch(2)
	require.NoError(t, err)

	require.ErrorIs(t, s.Commit(2), syscall.ENOSPC)

	again, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	batch, err := again.ReadBatch(10)
	require.NoError(t, err)
	require.Len(t, batch, 2)
	assert.Equal(t, `{"e":1}`, string(batch[0]))
	assert.Equal(t, `{"e":2}`, string(batch[1]))
}
