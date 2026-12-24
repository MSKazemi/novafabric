package spool

import (
	"errors"
	"io/fs"
	"os"
)

// errNotRegular is the reason OpenRegular gives for a directory, a FIFO, a device or a socket.
var errNotRegular = errors.New("not a regular file")

// OpenRegular opens a file inside a spool or dead-letter directory. It is os.OpenFile,
// except that path must be a regular file and not a link: whoever owns the directory may
// not be the one who runs the forwarder. A link to /dev/zero was read until the node was
// out of memory, and a FIFO kept the open waiting. Every error is an *fs.PathError.
func OpenRegular(path string, flag int, perm fs.FileMode) (*os.File, error) {
	f, err := os.OpenFile(path, flag|openUnfollowed, perm)
	if err != nil {
		return nil, err
	}
	info, err := f.Stat()
	if err == nil && !info.Mode().IsRegular() {
		err = &fs.PathError{Op: "open", Path: path, Err: errNotRegular}
	}
	if err == nil {
		err = makeBlocking(f)
	}
	if err != nil {
		_ = f.Close()
		return nil, err
	}
	return f, nil
}
