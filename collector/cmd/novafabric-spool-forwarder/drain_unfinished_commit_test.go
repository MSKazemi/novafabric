package main

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// stagedNames are the current name of a staged file and the one up to v0.123.0.
var stagedNames = []string{
	"00000000000000000007.99.0123456789abcdef.jsonl.staged", "00000000000000000007.99.jsonl.tmp",
}

// tempSegment is what a writer leaves when it is killed before it commits.
func tempSegment(t *testing.T, dir, name string, complete byte) string {
	t.Helper()
	var hdr [16]byte
	binary.LittleEndian.PutUint64(hdr[4:12], 7)
	hdr[12], hdr[13] = complete, 1
	path := filepath.Join(dir, name)
	body := append(hdr[:], []byte("{\"run_id\":\"killed\"}\n")...)
	require.NoError(t, os.WriteFile(path, body, 0o600))
	return path
}

// A job killed between writing an event and committing it leaves a complete temp file.
// The drain that follows at once does not send it (its writer could still be alive), so
// it must not report the spool as drained.
func TestJobEndDrainWithAnUncommittedCompleteEventIsIncomplete(t *testing.T) {
	for _, name := range stagedNames {
		dir := t.TempDir()
		tmp := tempSegment(t, dir, name, 1)

		code, pub := jobEndDrain(t, dir)

		assert.Equal(t, exitIncomplete, code)
		assert.Equal(t, 1, pub.published, "the committed event is still forwarded")
		assert.FileExists(t, tmp, "a later drain promotes and sends it")
	}
}

// A half-written event can never be sent: it does not hold the drain open.
func TestJobEndDrainIgnoresAHalfWrittenEvent(t *testing.T) {
	for _, name := range stagedNames {
		dir := t.TempDir()
		tempSegment(t, dir, name, 0)

		code, _ := jobEndDrain(t, dir)

		assert.Equal(t, 0, code)
	}
}
