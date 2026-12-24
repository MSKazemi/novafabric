//go:build unix

package spool

import (
	"io/fs"
	"os"
	"syscall"
)

// openUnfollowed refuses a link as the last part of the path, and does not wait for the
// other end of a FIFO.
const openUnfollowed = syscall.O_NOFOLLOW | syscall.O_NONBLOCK

// makeBlocking takes O_NONBLOCK off again. It was for the open only: what it means for a
// read is up to the filesystem.
func makeBlocking(f *os.File) error {
	conn, err := f.SyscallConn()
	if err != nil {
		return err
	}
	var setErr error
	if err := conn.Control(func(fd uintptr) { setErr = syscall.SetNonblock(int(fd), false) }); err != nil {
		return err
	}
	if setErr != nil {
		return &fs.PathError{Op: "open", Path: f.Name(), Err: setErr}
	}
	return nil
}
