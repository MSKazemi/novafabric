package spool

import (
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// formatCase is one directory of testdata/format_cases.json. The Python writer's tests read
// the same file: both sides must evict, number and resume alike.
type formatCase struct {
	Name       string
	Checkpoint *string
	Segments   []struct {
		Seq   uint64
		Lines []string
	}
	Others    []string
	Leftovers []struct {
		Name       string
		Seq        uint64
		Line       string
		Unfinished bool
	}
	Resume  *int64
	Evicted []uint64
	Read    []string
	NextSeq uint64 `json:"next_seq"`
}

func (c formatCase) plant(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	for _, seg := range c.Segments {
		writeSegmentOf(t, dir, seg.Seq, seg.Lines...)
	}
	for _, name := range c.Others {
		require.NoError(t, os.WriteFile(filepath.Join(dir, name), nil, 0o600))
	}
	for _, left := range c.Leftovers {
		hdr := segmentHeader{PID: 77, Seq: left.Seq, WriteComplete: 1, Version: headerVersion}
		if left.Unfinished {
			hdr.WriteComplete = 0
		}
		raw := hdr.encode()
		path := filepath.Join(dir, strings.ReplaceAll(left.Name, "{pid}", strconv.Itoa(os.Getpid())))
		require.NoError(t, os.WriteFile(path, append(raw[:], left.Line+"\n"...), 0o600))
		old := time.Now().Add(-2 * tmpGrace)
		require.NoError(t, os.Chtimes(path, old, old))
	}
	if c.Checkpoint != nil {
		require.NoError(t, os.WriteFile(filepath.Join(dir, checkpointFile), []byte(*c.Checkpoint), 0o600))
	}
	return dir
}

func TestFormatCases(t *testing.T) {
	raw, err := os.ReadFile("testdata/format_cases.json")
	require.NoError(t, err)
	var doc struct {
		Header struct {
			PID uint32
			Seq uint64
			Hex string
		}
		Cases []formatCase
	}
	require.NoError(t, json.Unmarshal(raw, &doc))
	require.NotEmpty(t, doc.Cases)

	hdr := segmentHeader{PID: doc.Header.PID, Seq: doc.Header.Seq, WriteComplete: 1, Version: headerVersion}.encode()
	assert.Equal(t, doc.Header.Hex, hex.EncodeToString(hdr[:]))

	for _, c := range doc.Cases {
		t.Run(c.Name, func(t *testing.T) {
			dir := c.plant(t)
			cp, err := LoadCheckpoint(dir)
			require.NoError(t, err)
			var resume *int64
			for _, seg := range c.Segments {
				if off, ok := partlyAcked(filepath.Join(dir, fmt.Sprintf("%020d.jsonl", seg.Seq)), cp); ok {
					resume = &off
				}
			}
			assert.Equal(t, c.Resume, resume)

			_, err = evictUntilFits(dir, 1, 1) // nothing fits: everything that may go, goes
			require.NoError(t, err)
			gone := map[uint64]bool{}
			for _, seq := range c.Evicted {
				gone[seq] = true
			}
			var kept []string
			for _, seg := range c.Segments {
				if !gone[seg.Seq] {
					kept = append(kept, fmt.Sprintf("%020d.jsonl", seg.Seq))
				}
			}
			assert.Equal(t, kept, segmentFiles(t, dir))
			for _, name := range c.Others {
				assert.FileExists(t, filepath.Join(dir, name))
			}

			s, err := NewSpool(c.plant(t), 1<<20, &noopMetrics{})
			require.NoError(t, err)
			if len(c.Leftovers) == 0 { // recovery has committed them, under numbers of their own
				assert.Equal(t, c.NextSeq, s.seqNum)
			}
			assert.Equal(t, append([]string(nil), c.Read...), drainAll(t, s))
		})
	}
}

// Nobody can tell whether a segment that cannot be opened holds unsent events. It was taken
// for acknowledged: the reader passed it, and the next commit deleted it.
func TestACheckpointSegmentThatCannotBeOpenedIsKept(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root opens any file")
	}
	dir := t.TempDir()
	writeSegmentOf(t, dir, 0, `{"e":1}`, `{"e":2}`)
	writeSegmentOf(t, dir, 1, `{"e":3}`)
	cp, err := LoadCheckpoint(dir)
	require.NoError(t, err)
	require.NoError(t, cp.Advance(0, 8))
	path := filepath.Join(dir, fmt.Sprintf("%020d.jsonl", 0))
	require.NoError(t, os.Chmod(path, 0))

	s, err := NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	_, err = s.ReadBatch(10)
	assert.ErrorIs(t, err, os.ErrPermission)
	_, err = evictUntilFits(dir, 1, 1)
	require.NoError(t, err)

	require.NoError(t, os.Chmod(path, 0o600))
	s, err = NewSpool(dir, 1<<20, &noopMetrics{})
	require.NoError(t, err)
	assert.Equal(t, []string{`{"e":2}`, `{"e":3}`}, drainAll(t, s))
}
