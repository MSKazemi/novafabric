package main

import (
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"time"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// lockFile is the file in the spool directory that a forwarder holds an exclusive flock on
// while it runs. It is empty and stays behind: removing it would let a third forwarder lock
// a new file while the second still waits on, or holds, the old one.
const lockFile = "forwarder.lock"

// dirLockWait is how long lockSpool tries to lock the directory. systemd-tmpfiles locks a
// directory below /tmp for a moment while it cleans it; that is not another forwarder.
const dirLockWait = 2 * time.Second

var (
	errSpoolLocked     = errors.New("another forwarder is draining this spool")
	errLockUnsupported = errors.New("this filesystem or platform has no flock")
)

// lockSpool makes this process the only forwarder of dir, creating dir if needed, until
// unlock is called or the process ends, however it ends. Two forwarders would each write
// their own position to the one checkpoint. It must be called before the spool is opened,
// which reads that checkpoint.
//
// The lock lives here, not in the spool package: the writers and the segment format rely on
// rename and link only. Where flock is unsupported (Lustre mounted without it) the forwarder
// warns and goes on, since refusing would leave every event there unsent; the checkpoint
// itself still refuses to move back (spool.ErrCheckpointMoved).
//
// The forwarder locks the directory too, because a full disk (no free inode, or a quota at
// its limit) has no room for a new lock file, and a forwarder that does not start never frees
// it. It then holds the directory alone, and one that starts later, when there is room for
// the file, still finds the directory locked. The directory alone would not do: over NFS its
// lock holds on one node only.
func lockSpool(dir string) (unlock func(), err error) {
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return nil, fmt.Errorf("create spool directory: %w", err)
	}
	path := filepath.Join(dir, lockFile)
	// Writable, because NFS refuses an exclusive lock on a read-only file.
	f, err := spool.OpenRegular(path, os.O_RDWR|os.O_CREATE, 0o600)
	noRoom := spool.DiskFull(err)
	if err != nil && !noRoom {
		return nil, fmt.Errorf("open spool lock: %w", err)
	}
	if noRoom {
		slog.Warn("the disk has no room for the lock file; locking the spool directory only", "error", err)
	} else if err := lockOrWarn(path, f); err != nil {
		_ = f.Close()
		return nil, err
	}

	d, err := os.Open(dir)
	if err != nil {
		_ = f.Close() // a nil *os.File only returns an error
		return nil, fmt.Errorf("open spool directory: %w", err)
	}
	unlock = func() { _, _ = d.Close(), f.Close() }
	err = flockExclusive(d)
	for deadline := time.Now().Add(dirLockWait); errors.Is(err, errSpoolLocked) && time.Now().Before(deadline); {
		time.Sleep(50 * time.Millisecond)
		err = flockExclusive(d)
	}
	switch {
	case errors.Is(err, errSpoolLocked), err != nil && noRoom && !errors.Is(err, errLockUnsupported):
		unlock()
		return nil, fmt.Errorf("lock %s: %w", dir, err)
	case err != nil && noRoom:
		warnUnlocked(dir, err)
	}
	return unlock, nil // with the file locked, a directory that cannot be is no reason to stop
}

// lockOrWarn locks f, or warns and goes on where flock is unsupported.
func lockOrWarn(path string, f *os.File) error {
	err := flockExclusive(f)
	if errors.Is(err, errLockUnsupported) {
		warnUnlocked(path, err)
		return nil
	}
	if err != nil {
		return fmt.Errorf("lock %s: %w", path, err)
	}
	return nil
}

func warnUnlocked(path string, err error) {
	slog.Warn("the spool cannot be locked; make sure no other forwarder drains it",
		"lock", path, "error", err)
}
