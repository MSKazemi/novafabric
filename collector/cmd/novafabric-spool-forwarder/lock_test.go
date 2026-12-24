package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func drainArgs(dir string) []string {
	// Nothing listens there: a forwarder that gets past the spool exits 1.
	return []string{"--spool", dir, "--drain-until-empty", "--nats", "tls://127.0.0.1:1"}
}

func TestASecondForwarderOnTheSameSpoolIsRefused(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "spool") // the first one creates it
	unlock, err := lockSpool(dir)
	require.NoError(t, err)

	var out bytes.Buffer
	assert.Equal(t, exitLocked, run(drainArgs(dir), &out))

	other := t.TempDir()
	assert.Equal(t, exitFailure, run(drainArgs(other), &out), "another spool is not affected")

	unlock()
	assert.Equal(t, exitFailure, run(drainArgs(dir), &out), "the lock ends with its holder")
	assert.Equal(t, exitFailure, run(drainArgs(dir), &out), "and a finished run holds none")
}

func TestASpoolWhoseLockFileCannotBeOpenedIsRefused(t *testing.T) {
	dir := t.TempDir()
	require.NoError(t, os.Mkdir(filepath.Join(dir, lockFile), 0o750))
	var out bytes.Buffer
	assert.Equal(t, exitFailure, run(drainArgs(dir), &out))
}
