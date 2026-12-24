//go:build unix

package main

import (
	"os"
	"path/filepath"
	"syscall"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The spool's owner may have put something else where the lock file belongs.
func TestALockFileThatIsALinkOrAFIFOIsRefused(t *testing.T) {
	target := filepath.Join(t.TempDir(), "target")
	for name, plant := range map[string]func(path string) error{
		"link": func(path string) error { return os.Symlink(target, path) },
		"FIFO": func(path string) error { return syscall.Mkfifo(path, 0o600) },
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			require.NoError(t, plant(filepath.Join(dir, lockFile)))
			_, err := lockSpool(dir)
			assert.ErrorContains(t, err, "open spool lock")
			assert.NoFileExists(t, target)
		})
	}
}
