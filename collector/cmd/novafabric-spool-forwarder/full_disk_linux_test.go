package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/internal/hpc"
	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

const fullDiskEnv = "NF_TEST_FULL_DISK"

// onSmallDisk runs the calling test again in a child process that may mount a file system of
// its own, without root, and reports whether this is that child. In the child, dir is an
// empty tmpfs with the given mount options.
func onSmallDisk(t *testing.T, options string) (dir string, child bool) {
	t.Helper()
	if os.Getenv(fullDiskEnv) == t.Name() {
		dir := t.TempDir()
		require.NoError(t, syscall.Mount("tmpfs", dir, "tmpfs", 0, options))
		t.Cleanup(func() { _ = syscall.Unmount(dir, 0) })
		return dir, true
	}
	if os.Getenv(fullDiskEnv) != "" {
		return "", false
	}
	inNamespace := func(name string, args ...string) *exec.Cmd {
		cmd := exec.Command(name, args...)
		cmd.Env = append(os.Environ(), fullDiskEnv+"="+t.Name())
		cmd.SysProcAttr = &syscall.SysProcAttr{
			Cloneflags:  syscall.CLONE_NEWUSER | syscall.CLONE_NEWNS,
			UidMappings: []syscall.SysProcIDMap{{HostID: os.Getuid(), Size: 1}},
			GidMappings: []syscall.SysProcIDMap{{HostID: os.Getgid(), Size: 1}},
		}
		return cmd
	}
	if err := inNamespace("mount", "-t", "tmpfs", "tmpfs", t.TempDir()).Run(); err != nil {
		t.Skipf("this machine does not let a user mount a tmpfs: %v", err)
	}
	pattern := "^" + strings.ReplaceAll(t.Name(), "/", "$/^") + "$"
	out, err := inNamespace(os.Args[0], "-test.run="+pattern, "-test.v").CombinedOutput()
	require.NoError(t, err, "%s", out)
	require.Contains(t, string(out), "--- PASS: "+t.Name())
	return "", false
}

// fillWithEvents commits events in dir until the disk takes no more, and returns how many.
func fillWithEvents(t *testing.T, dir string) int {
	t.Helper()
	for seq := 0; ; seq++ {
		require.Less(t, seq, 1000, "the disk does not fill up")
		var hdr [16]byte
		binary.LittleEndian.PutUint64(hdr[4:12], uint64(seq))
		hdr[12], hdr[13] = 1, 1
		path := filepath.Join(dir, fmt.Sprintf("%020d.jsonl", seq))
		err := os.WriteFile(path, append(hdr[:], fmt.Sprintf(`{"run_id":"r","e":%d}`+"\n", seq)...), 0o600)
		if errors.Is(err, syscall.ENOSPC) {
			_ = os.Remove(path) // out of blocks, the file exists and is empty
			require.Greater(t, seq, 3)
			return seq
		}
		require.NoError(t, err)
	}
}

var smallDisks = map[string]string{
	"no free inodes": "nr_inodes=12",
	"no free blocks": "size=64k",
}

// A forwarder that finds the disk full of events is what frees it. It exited 1 instead,
// because it could not create its lock file.
func TestAForwarderStartsOnAFullDiskAndFreesIt(t *testing.T) {
	for name, mountOptions := range smallDisks {
		t.Run(strings.ReplaceAll(name, " ", "-"), func(t *testing.T) {
			dir, child := onSmallDisk(t, mountOptions)
			if !child {
				return
			}
			events := fillWithEvents(t, dir)

			unlock, err := lockSpool(dir)
			require.NoError(t, err)
			defer unlock()
			var out bytes.Buffer
			assert.Equal(t, exitLocked, run(drainArgs(dir), &out), "the disk is full")

			store, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
			require.NoError(t, err)
			pub := &acceptAll{}
			opts := &options{spoolDir: dir, prefix: "p", maxEvents: 1000, maxPasses: 5, drainTimeout: time.Minute}
			assert.Equal(t, 0, runJobEndDrain(context.Background(), opts, store, pub))
			assert.Equal(t, events, pub.published)
			left, err := filepath.Glob(filepath.Join(dir, "*.jsonl"))
			require.NoError(t, err)
			assert.Empty(t, left, "the acknowledged segments are gone")

			// There is room for a lock file now, but the first forwarder still runs.
			assert.Equal(t, exitLocked, run(drainArgs(dir), &out), "the disk has room again")
			unlock()
			assert.Equal(t, exitFailure, run(drainArgs(dir), &out), "the lock ends with its holder")
		})
	}
}

// A forwarder killed between saving its position and deleting what it had sent leaves
// segments that nothing removed until the next event was sent. On a full disk no writer can
// add that event.
func TestAForwarderFreesAFullDiskWithNothingLeftToSend(t *testing.T) {
	dir, child := onSmallDisk(t, "nr_inodes=12")
	if !child {
		return
	}
	cp, err := spool.LoadCheckpoint(dir)
	require.NoError(t, err)
	require.NoError(t, cp.Advance(1000, 0))
	fillWithEvents(t, dir)

	unlock, err := lockSpool(dir)
	require.NoError(t, err)
	defer unlock()
	store, err := hpc.NewSpoolStore(dir, spoolSizeBound, nil)
	require.NoError(t, err)
	pub := &acceptAll{}
	opts := &options{spoolDir: dir, prefix: "p", maxEvents: 1000, maxPasses: 5, drainTimeout: time.Minute}
	assert.Equal(t, 0, runJobEndDrain(context.Background(), opts, store, pub))
	assert.Zero(t, pub.published)
	left, err := filepath.Glob(filepath.Join(dir, "*.jsonl"))
	require.NoError(t, err)
	assert.Empty(t, left)
}
