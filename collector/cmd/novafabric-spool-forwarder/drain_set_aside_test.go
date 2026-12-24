package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/internal/hpc"
	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

type acceptAll struct{ published int }

func (p *acceptAll) Publish(string, []byte) error { p.published++; return nil }

func jobEndDrain(t *testing.T, dir string) (int, *acceptAll) {
	t.Helper()
	store, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
	require.NoError(t, err)
	t.Cleanup(func() { _ = store.Close() })
	require.NoError(t, store.Write([]byte(`{"run_id":"r"}`)))
	pub := &acceptAll{}
	opts := &options{spoolDir: dir, prefix: "p", maxEvents: 10, maxPasses: 5, drainTimeout: time.Minute}
	return runJobEndDrain(context.Background(), opts, store, pub), pub
}

func TestJobEndDrainOfAReadableSpoolSucceeds(t *testing.T) {
	code, pub := jobEndDrain(t, t.TempDir())
	assert.Equal(t, 0, code)
	assert.Equal(t, 1, pub.published)
}

// A segment the reader sets aside was never sent: exit 0 would tell the job
// epilog the spool is drained and can be cleared.
func TestJobEndDrainWithASetAsideSegmentIsIncomplete(t *testing.T) {
	dir := t.TempDir()
	bad := filepath.Join(dir, "00000000000000000000.jsonl")
	require.NoError(t, os.WriteFile(bad, []byte("not a segment header\n"), 0o600))

	code, pub := jobEndDrain(t, dir)

	assert.Equal(t, exitIncomplete, code)
	assert.Equal(t, 1, pub.published, "the readable event is still forwarded")
}

// The byte limit leaves events in the spool, so the epilog must not take it for drained.
func TestJobEndDrainAtItsByteLimitIsIncomplete(t *testing.T) {
	dir := t.TempDir()
	store, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
	require.NoError(t, err)
	t.Cleanup(func() { _ = store.Close() })
	for range 3 {
		require.NoError(t, store.Write([]byte(`{"run_id":"r"}`)))
	}
	opts := &options{spoolDir: dir, prefix: "p", maxEvents: 10, maxPasses: 5, drainTimeout: time.Minute, maxDrainBytes: 28}
	pub := &acceptAll{}
	assert.Equal(t, exitIncomplete, runJobEndDrain(context.Background(), opts, store, pub))
	assert.Equal(t, 2, pub.published)
}

type refuseAll struct{}

func (refuseAll) Publish(string, []byte) error {
	return fmt.Errorf("%w: too large", spool.ErrEventRefused)
}

// The same for an event the destination refused: the drain ends, but not as "all sent".
func TestJobEndDrainWithARefusedEventIsIncomplete(t *testing.T) {
	dir := t.TempDir()
	store, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
	require.NoError(t, err)
	t.Cleanup(func() { _ = store.Close() })
	require.NoError(t, store.Write([]byte(`{"run_id":"r"}`)))
	opts := &options{spoolDir: dir, prefix: "p", maxEvents: 10, maxPasses: 5, drainTimeout: time.Minute}

	assert.Equal(t, exitIncomplete, runJobEndDrain(context.Background(), opts, store, refuseAll{}))
}

// Refused events count toward the byte limit: a spool full of them must not keep the epilog busy.
func TestJobEndDrainCountsRefusedEventsTowardItsByteLimit(t *testing.T) {
	dir := t.TempDir()
	store, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
	require.NoError(t, err)
	t.Cleanup(func() { _ = store.Close() })
	for _, run := range []string{"a", "b", "c"} {
		require.NoError(t, store.Write([]byte(`{"run_id":"`+run+`"}`)))
	}
	opts := &options{spoolDir: dir, prefix: "p", maxEvents: 10, maxPasses: 5, drainTimeout: time.Minute, maxDrainBytes: 28}

	assert.Equal(t, exitIncomplete, runJobEndDrain(context.Background(), opts, store, refuseAll{}))
	refused, err := filepath.Glob(filepath.Join(dir, "refused-*.unreadable"))
	require.NoError(t, err)
	assert.Len(t, refused, 2)
	pub := &acceptAll{}
	again, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
	require.NoError(t, err)
	t.Cleanup(func() { _ = again.Close() })
	assert.Equal(t, exitIncomplete, runJobEndDrain(context.Background(), opts, again, pub))
	assert.Equal(t, 1, pub.published, "the event behind the limit is still there")
}
