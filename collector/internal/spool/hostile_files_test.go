//go:build unix

package spool

import (
	"bytes"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// A job's user owns the spool that the job epilog drains, outside the job's memory limit.
// These files are what such a user can put there.

// promptly fails the test, instead of hanging it, if fn waits for a FIFO's other end.
func promptly(t *testing.T, fn func()) {
	t.Helper()
	done := make(chan struct{})
	go func() { defer close(done); fn() }()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("it waits for the other end of a FIFO")
	}
}

// plantings are the ways to put something other than a regular file at path. good is a
// valid file of the kind that belongs there: without the check, a link to it is used.
var plantings = map[string]func(t *testing.T, good, path string){
	"link": func(t *testing.T, good, path string) { require.NoError(t, os.Symlink(good, path)) },
	"FIFO": func(t *testing.T, _, path string) { require.NoError(t, syscall.Mkfifo(path, 0o600)) },
}

func TestASpoolFileThatIsALinkOrAFIFOIsNotOpened(t *testing.T) {
	checkpoint := func(t *testing.T) string {
		good := filepath.Join(t.TempDir(), "good")
		require.NoError(t, os.WriteFile(good, []byte(`{"last_ack_seq":0,"last_ack_offset":8}`), 0o600))
		return good
	}
	segment := func(t *testing.T) string {
		dir := t.TempDir()
		writeSegmentOf(t, dir, 0, `{"e":1}`, `{"e":2}`)
		return filepath.Join(dir, "00000000000000000000.jsonl")
	}
	for kind, plant := range plantings {
		t.Run("checkpoint "+kind, func(t *testing.T) {
			dir := t.TempDir()
			plant(t, checkpoint(t), filepath.Join(dir, checkpointFile))
			promptly(t, func() {
				_, err := LoadCheckpoint(dir)
				assert.Error(t, err)
			})
		})
		t.Run("staged checkpoint "+kind, func(t *testing.T) {
			dir, good := t.TempDir(), checkpoint(t)
			before, err := os.ReadFile(good)
			require.NoError(t, err)
			cp, err := LoadCheckpoint(dir)
			require.NoError(t, err)
			plant(t, good, filepath.Join(dir, checkpointFile+".tmp"))
			promptly(t, func() { assert.Error(t, cp.Advance(7, 7)) })
			after, err := os.ReadFile(good)
			require.NoError(t, err)
			assert.Equal(t, before, after, "nothing is written through the link")
		})
		t.Run("segment "+kind, func(t *testing.T) {
			dir := t.TempDir()
			path := filepath.Join(dir, "00000000000000000000.jsonl")
			plant(t, segment(t), path)
			writeSegmentOf(t, dir, 1, `{"e":3}`)
			promptly(t, func() {
				s, err := NewSpool(dir, 1<<20, &noopMetrics{})
				if !assert.NoError(t, err) {
					return
				}
				got, err := s.ReadBatch(10)
				assert.Error(t, err)
				assert.Empty(t, got)
			})
			_, err := os.Lstat(path)
			assert.NoError(t, err, "it is kept")
		})
		t.Run("segment of the checkpoint "+kind, func(t *testing.T) {
			dir := t.TempDir()
			cp, err := LoadCheckpoint(dir)
			require.NoError(t, err)
			require.NoError(t, cp.Advance(0, 8))
			path := filepath.Join(dir, "00000000000000000000.jsonl")
			plant(t, segment(t), path)
			promptly(t, func() {
				_, partly := partlyAcked(path, cp)
				assert.True(t, partly, "nobody can tell, so it is kept")
				s, err := NewSpool(dir, 1<<20, &noopMetrics{})
				if assert.NoError(t, err) {
					_, err = s.ReadBatch(10)
					assert.Error(t, err)
				}
			})
		})
		t.Run("staged event "+kind, func(t *testing.T) {
			dir := t.TempDir()
			path := filepath.Join(dir, "00000000000000000000.7.jsonl.staged")
			plant(t, segment(t), path)
			promptly(t, func() {
				_, _, err := stagedHeader(path)
				assert.Error(t, err)
				assert.Error(t, setHeaderSeq(path, 3))
				n, err := UncommittedEvents(dir, 0)
				assert.NoError(t, err)
				assert.Equal(t, 1, n, "it may hold an event, so the spool is not drained")
			})
		})
		t.Run("dead letters "+kind, func(t *testing.T) {
			d, err := NewDLQ(t.TempDir())
			require.NoError(t, err)
			good := filepath.Join(t.TempDir(), "good")
			require.NoError(t, os.WriteFile(good, []byte("{}\n"), 0o600))
			for _, day := range []int{0, 1} { // the test may run at midnight
				plant(t, good, filepath.Join(d.dir, fmt.Sprintf("dlq-%s.jsonl",
					time.Now().UTC().AddDate(0, 0, day).Format("2006-01-02"))))
			}
			promptly(t, func() {
				assert.Error(t, d.Write([]byte(`{"e":1}`)))
				assert.ErrorIs(t, d.Replay(func([]byte) error { return nil }), errFileSkipped)
			})
		})
	}
}

func TestOpenRegularOpensARegularFileToBlockOnReads(t *testing.T) {
	path := filepath.Join(t.TempDir(), "f")
	f, err := OpenRegular(path, os.O_RDWR|os.O_CREATE, 0o600)
	require.NoError(t, err)
	defer f.Close()
	conn, err := f.SyscallConn()
	require.NoError(t, err)
	require.NoError(t, conn.Control(func(fd uintptr) {
		flags, _, errno := syscall.Syscall(syscall.SYS_FCNTL, fd, syscall.F_GETFL, 0)
		assert.Zero(t, errno)
		assert.Zero(t, flags&syscall.O_NONBLOCK)
	}))

	_, err = OpenRegular(t.TempDir(), os.O_RDONLY, 0)
	var pathErr *fs.PathError
	require.ErrorAs(t, err, &pathErr, "the reader keeps a segment on a PathError")
	assert.ErrorIs(t, err, errNotRegular)
	_, err = OpenRegular(path+".missing", os.O_RDONLY, 0)
	assert.ErrorIs(t, err, fs.ErrNotExist)
}

func TestACheckpointOfAnySizeIsNotReadWhole(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, checkpointFile)
	content := `{"last_ack_seq":3,"last_ack_offset":8}`
	pad := func(n int) { // spaces are valid JSON, so only the size is wrong
		require.NoError(t, os.WriteFile(path, []byte(content+strings.Repeat(" ", n-len(content))), 0o600))
	}
	pad(maxCheckpointBytes)
	cp, err := LoadCheckpoint(dir)
	require.NoError(t, err)
	assert.Equal(t, uint64(3), cp.LastAckSeq())

	pad(maxCheckpointBytes + 1)
	_, err = LoadCheckpoint(dir)
	assert.ErrorContains(t, err, "larger than")
}

// A segment was loaded whole, whatever the batch size, and so could take all memory.
func TestASegmentLargerThanABatchIsReadInParts(t *testing.T) {
	dir := t.TempDir()
	big := strings.Repeat("x", MaxEventBytes-20)
	var want []string
	for i := range 40 {
		want = append(want, fmt.Sprintf(`{"n":%03d,"x":"%s"}`, i, big))
	}
	writeSegmentOf(t, dir, 0, want...)
	writeSegmentOf(t, dir, 1, `{"last":1}`)
	want = append(want, `{"last":1}`)
	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)

	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	batch, err := s.ReadBatch(2)
	runtime.ReadMemStats(&after)
	require.NoError(t, err)
	require.Len(t, batch, 2)
	assert.Less(t, after.TotalAlloc-before.TotalAlloc, uint64(8<<20), "two events of 1 MiB")
	assert.False(t, s.StoppedForSize())
	var got []string
	keep := func() {
		size := 0
		for _, ev := range batch {
			got, size = append(got, string(ev)), size+len(ev)
		}
		assert.LessOrEqual(t, size, maxBatchBytes)
		require.NoError(t, s.Commit(len(batch)))
	}
	keep()

	batch, err = s.ReadBatch(1000)
	require.NoError(t, err)
	assert.True(t, s.StoppedForSize(), "there is more to read")
	assert.Greater(t, len(batch), 10)
	keep()

	// A new process goes on in the middle of the segment, and nothing is sent twice.
	s, err = NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	for {
		batch, err = s.ReadBatch(1000)
		require.NoError(t, err)
		if len(batch) == 0 {
			break
		}
		keep()
	}
	assert.True(t, want[0] == got[0] && strings.Join(want, "\n") == strings.Join(got, "\n"),
		"every event once and in order: got %d, want %d", len(got), len(want))
	assert.False(t, s.StoppedForSize())
	assert.Empty(t, segmentFiles(t, dir), "a segment sent whole is removed")
}

func TestEmptyLinesCountTowardTheBatchSize(t *testing.T) {
	dir := t.TempDir()
	const lines = 1 << 20
	writeSegmentOf(t, dir, 0, strings.Repeat("\n", lines-1)) // one more ends the event
	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	total := 0
	for {
		batch, err := s.ReadBatch(10 * lines)
		require.NoError(t, err)
		if len(batch) == 0 {
			break
		}
		assert.LessOrEqual(t, len(batch), maxBatchBytes/eventOverhead)
		total += len(batch)
		require.NoError(t, s.Commit(len(batch)))
	}
	assert.Equal(t, lines, total)
}

// What was readable before a line that is too long may be sent already; the segment is
// then still set aside whole, never deleted.
func TestALineThatIsTooLongAfterABatchSetsTheSegmentAside(t *testing.T) {
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":1}`, `{"e":2}`, strings.Repeat("x", maxLineBytes+1), `{"e":3}`)
	writeSegmentOf(t, dir, 1, `{"e":4}`)
	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	got := drain(t, s, 2)
	assert.Equal(t, `{"e":1} {"e":2} {"e":4}`, string(bytes.Join(got, []byte(" "))))
	assert.Len(t, setAside(t, dir), 1)
	assert.Empty(t, segmentFiles(t, dir))
}

// Each unreadable segment had its own line in the drain's log, which is root's.
func TestManyUnreadableSegmentsAreLoggedOnce(t *testing.T) {
	dir := t.TempDir()
	for seq := range uint64(200) {
		writeSegmentOf(t, dir, seq, `{"e":1}`)
		breakVersion(t, filepath.Join(dir, fmt.Sprintf("%020d.jsonl", seq)))
		staged := filepath.Join(dir, StagedName(1000+seq))
		require.NoError(t, os.WriteFile(staged, nil, 0o600))
		old := time.Now().Add(-2 * tmpGrace)
		require.NoError(t, os.Chtimes(staged, old, old))
	}
	var log bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&log, nil)))
	defer slog.SetDefault(previous)

	s, err := NewSpool(dir, 1<<30, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, maxWarnings+1, strings.Count(log.String(), "\n"), log.String())
	log.Reset()
	require.Empty(t, drain(t, s, 10))
	assert.Equal(t, maxWarnings+1, strings.Count(log.String(), "\n"), log.String())
	assert.Contains(t, log.String(), "not_logged=195")
	assert.Len(t, setAside(t, dir), 200)
}
