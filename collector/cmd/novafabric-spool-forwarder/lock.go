package main

import (
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
)

// lockFile is the file in the spool directory that a forwarder holds an exclusive flock on
// while it runs. It is empty and stays behind: removing it would let a third forwarder lock
// a new file while the second still waits on, or holds, the old one.
const lockFile = "forwarder.lock"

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
func lockSpool(dir string) (unlock func(), err error) {
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return nil, fmt.Errorf("create spool directory: %w", err)
	}
	path := filepath.Join(dir, lockFile)
	// Writable, because NFS refuses an exclusive lock on a read-only file.
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open spool lock: %w", err)
	}
	switch err := flockExclusive(f); {
	case errors.Is(err, errLockUnsupported):
		slog.Warn("the spool cannot be locked; make sure no other forwarder drains it",
			"lock", path, "error", err)
	case err != nil:
		_ = f.Close()
		return nil, fmt.Errorf("lock %s: %w", path, err)
	}
	return func() { _ = f.Close() }, nil
}
