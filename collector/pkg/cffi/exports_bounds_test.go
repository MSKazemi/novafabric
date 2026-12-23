//go:build cgo

package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// The reader skips a segment with a line over spool.MaxEventBytes and acknowledges past
// it, so a write that returned success would be lost.
func TestAnEventTheForwarderCannotReadIsRefused(t *testing.T) {
	dir := t.TempDir()
	newProcess()
	err := writeSegment(dir, make([]byte, spool.MaxEventBytes+1))
	if !errors.Is(err, spool.ErrEventTooLarge) {
		t.Fatalf("want ErrEventTooLarge, got %v", err)
	}
	if segs := segments(t, dir); len(segs) != 0 {
		t.Fatalf("want no segment, got %v", segs)
	}
}

// Between choosing a sequence and linking it, another writer may commit that sequence
// and the forwarder may drain it. The reader never looks at it again.
func TestASequenceDrainedWhileTheWriterHeldItIsNotReused(t *testing.T) {
	dir := t.TempDir()
	newProcess()
	real := linkFile
	t.Cleanup(func() { linkFile = real })
	first := true
	linkFile = func(src, dst string) error {
		if first {
			first = false
			cp := []byte(`{"last_ack_seq":0,"last_ack_offset":0,"initialized":true}`)
			if err := os.WriteFile(filepath.Join(dir, "checkpoint.json"), cp, 0o600); err != nil {
				return err
			}
		}
		return real(src, dst)
	}
	if err := writeSegment(dir, []byte(`{"i":1}`)); err != nil {
		t.Fatal(err)
	}
	segs := segments(t, dir)
	if len(segs) != 1 || filepath.Base(segs[0]) != "00000000000000000001.jsonl" {
		t.Fatalf("want one segment at seq 1, above the checkpoint, got %v", segs)
	}
	raw, err := os.ReadFile(segs[0])
	if err != nil {
		t.Fatal(err)
	}
	if raw[4] != 1 {
		t.Fatalf("header sequence = %d, want 1", raw[4])
	}
}

// C.GoBytes panics on a negative length, taking the host process down with it.
func TestABadEventLengthIsRefusedBeforeTheCopy(t *testing.T) {
	if err := checkEventLen(-1); err == nil {
		t.Fatal("want an error for a negative length")
	}
	if err := checkEventLen(spool.MaxEventBytes + 2); !errors.Is(err, spool.ErrEventTooLarge) {
		t.Fatalf("want ErrEventTooLarge, got %v", err)
	}
	for _, n := range []int{0, 1, spool.MaxEventBytes + 1} {
		if err := checkEventLen(n); err != nil {
			t.Fatalf("length %d: %v", n, err)
		}
	}
}
