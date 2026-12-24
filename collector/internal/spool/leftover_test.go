package spool

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// leaveStaged plants a complete event a killed writer left in dir, older than tmpGrace.
func leaveStaged(t *testing.T, dir, name string, seq uint64, event string) string {
	t.Helper()
	hdr := segmentHeader{PID: 77, Seq: seq, WriteComplete: 1, Version: headerVersion}.encode()
	path := filepath.Join(dir, name)
	require.NoError(t, os.WriteFile(path, append(hdr[:], event+"\n"...), 0o600))
	old := time.Now().Add(-2 * tmpGrace)
	require.NoError(t, os.Chtimes(path, old, old))
	return path
}

// The spool's own writer staged an event under a name without a PID and truncated what was
// there: the event of the writer that was killed before it.
func TestSpoolWriteKeepsALeftoverOfTheSameNumber(t *testing.T) {
	dir := t.TempDir()
	left := leaveStaged(t, dir, "00000000000000000000.jsonl.tmp", 0, `{"left":1}`)
	require.NoError(t, os.Chtimes(left, time.Now(), time.Now())) // too young for recovery

	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"e":1}`)))
	raw, err := os.ReadFile(left)
	require.NoError(t, err)
	assert.Equal(t, `{"left":1}`+"\n", string(raw[headerSize:]))
}

// A writer killed after it committed its event, before it removed the staged name: the event
// is in the spool already and is not sent twice.
func TestRecoveryDoesNotRepeatACommittedLeftover(t *testing.T) {
	dir := t.TempDir()
	left := leaveStaged(t, dir, "00000000000000000000.77.0123456789abcdef.jsonl.staged", 0, `{"left":1}`)
	require.NoError(t, os.Link(left, filepath.Join(dir, "00000000000000000000.jsonl")))

	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, []string{`{"left":1}`}, drainAll(t, s))
	assert.NoFileExists(t, left)
}

// Recovery deletes only what it knows to be half-written. A leftover it cannot read or
// commit now stays for the next start.
func TestRecoveryKeepsALeftoverItCannotCommit(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root opens any file")
	}
	dir := t.TempDir()
	left := leaveStaged(t, dir, "00000000000000000000.77.jsonl.tmp", 0, `{"left":1}`)
	require.NoError(t, os.Chmod(left, 0))

	_, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	require.FileExists(t, left)
	n, err := UncommittedEvents(dir, 0)
	require.NoError(t, err)
	assert.Equal(t, 1, n, "a drain must not call this spool empty")

	require.NoError(t, os.Chmod(left, 0o600))
	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, []string{`{"left":1}`}, drainAll(t, s))
}

func TestStagedNamesDoNotRepeat(t *testing.T) {
	seen := map[string]bool{}
	for i := 0; i < 1000; i++ {
		name := StagedName(3)
		require.Regexp(t, fmt.Sprintf(`^0{19}3\.%d\.[0-9a-f]{16}\.jsonl\.staged$`, os.Getpid()), name)
		require.False(t, seen[name])
		seen[name] = true
	}
}
