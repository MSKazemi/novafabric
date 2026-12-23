package spool

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestParseMaxBytes(t *testing.T) {
	got, err := ParseMaxBytes("")
	require.NoError(t, err)
	assert.Equal(t, int64(DefaultMaxMB)<<20, got)
	got, err = ParseMaxBytes(" 32 ")
	require.NoError(t, err)
	assert.Equal(t, int64(32)<<20, got)
	for _, bad := range []string{"0", "15", "-1", "1.5", "lots"} {
		_, err := ParseMaxBytes(bad)
		assert.Error(t, err, bad)
	}
}

func TestBudgetRefusesAndCountsWhenNothingIsAcknowledged(t *testing.T) {
	dir := t.TempDir()
	kept := filepath.Join(dir, "00000000000000000000.jsonl")
	require.NoError(t, os.WriteFile(kept, make([]byte, 100), 0o600))

	var b Budget
	require.NoError(t, b.Reserve(dir, 20, 120))
	require.ErrorIs(t, b.Reserve(dir, 30, 120), ErrBackpressure)
	assert.Equal(t, uint64(1), b.Refused())
	assert.FileExists(t, kept)
}

func TestSpoolRefusesAndCountsAnEventThatWouldCrossTheBound(t *testing.T) {
	s, err := NewSpool(t.TempDir(), 40, &noopMetrics{})
	require.NoError(t, err)
	require.NoError(t, s.Write([]byte(`{"a":1}`))) // 16 + 7 + 1 = 24 bytes
	require.ErrorIs(t, s.Write([]byte(`{"a":2}`)), ErrBackpressure)
	assert.Equal(t, uint64(1), s.Stats().RefusedWrites)
}
