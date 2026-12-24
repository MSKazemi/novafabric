package main

import (
	"bytes"
	"testing"

	"github.com/stretchr/testify/assert"
)

// Job-end mode: its limits are checked before the spool is opened or NATS
// is dialled, so each case is a usage error with no network and no spool access.

func TestDrainUntilEmptyRefusesANonPositivePassLimit(t *testing.T) {
	var out bytes.Buffer
	args := []string{"--spool", t.TempDir(), "--drain-until-empty", "--max-passes", "0"}
	assert.Equal(t, exitUsage, run(args, &out))
	assert.Contains(t, out.String(), "--max-passes and --drain-timeout must be positive")
}

func TestDrainUntilEmptyRefusesANegativeByteLimit(t *testing.T) {
	var out bytes.Buffer
	args := []string{"--spool", t.TempDir(), "--drain-until-empty", "--max-drain-bytes", "-1"}
	assert.Equal(t, exitUsage, run(args, &out))
	assert.Contains(t, out.String(), "--max-drain-bytes not negative")
}

func TestDrainUntilEmptyRefusesANonPositiveTimeLimit(t *testing.T) {
	var out bytes.Buffer
	args := []string{"--spool", t.TempDir(), "--drain-until-empty", "--drain-timeout", "0s"}
	assert.Equal(t, exitUsage, run(args, &out))
	assert.Contains(t, out.String(), "--max-passes and --drain-timeout must be positive")
}
