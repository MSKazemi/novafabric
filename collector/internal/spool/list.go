package spool

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
)

// ErrTooManyFiles is returned when a spool directory holds more entries than its reader
// takes (WithMaxFiles). Nothing in it was changed or sent.
var ErrTooManyFiles = errors.New("spool: too many files in the directory")

// listBatch is how many directory entries are in memory at a time.
const listBatch = 1024

// eachEntry calls fn for every entry of dir, in the directory's own order. os.ReadDir takes
// the whole listing into memory first, and a filesystem that the owner of the directory
// mounted there can make it endless. More than maxFiles entries (0: no limit) are an error,
// after fn has seen maxFiles of them; the caller must not use what fn collected then, because
// an event that is missing from it may come before one that is there.
func eachEntry(dir string, maxFiles int, fn func(fs.DirEntry)) error {
	f, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer f.Close()
	seen := 0
	for {
		entries, err := f.ReadDir(listBatch)
		for _, e := range entries {
			if seen++; maxFiles > 0 && seen > maxFiles {
				return fmt.Errorf("%w: more than %d", ErrTooManyFiles, maxFiles)
			}
			fn(e)
		}
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
	}
}
