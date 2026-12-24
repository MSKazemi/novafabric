package spool

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// The byte bound of a spool directory, shared with the Python writer
// (novafabric.collector_cffi.spool): same variable, default, minimum and rules.
const (
	MaxMBEnv     = "NOVAFABRIC_SPOOL_MAX_MB"
	DefaultMaxMB = 256
	MinMaxMB     = 16
)

// rescanInterval is how long a full verdict, or the running byte total, is trusted.
var rescanInterval = time.Second

// ParseMaxBytes turns a NOVAFABRIC_SPOOL_MAX_MB value into bytes. Blank means the
// default; there is no unbounded value.
func ParseMaxBytes(raw string) (int64, error) {
	text := strings.TrimSpace(raw)
	if text == "" {
		return DefaultMaxMB << 20, nil
	}
	mb, err := strconv.ParseUint(text, 10, 43) // 43 bits of MiB still fit int64 bytes
	if err != nil || mb < MinMaxMB {
		return 0, fmt.Errorf("spool: %s=%q is not a whole number of MiB of at least %d",
			MaxMBEnv, raw, MinMaxMB)
	}
	return int64(mb) << 20, nil
}

// SegmentBytes is the on-disk size of the segment holding one checked event.
func SegmentBytes(event []byte) int64 { return int64(headerSize + len(event) + 1) }

// Budget keeps spool directories under a byte bound for writers that do not hold a
// Spool. Acknowledged segments are evicted oldest-first, down to 90% of the bound; an
// unforwarded or set-aside segment never is. The total is a running estimate, so
// writers in several processes can overshoot by what they write within one
// rescanInterval. The zero value is ready to use and goroutine-safe.
type Budget struct {
	mu      sync.Mutex
	dirs    map[string]*dirUsage
	refused uint64
}

type dirUsage struct {
	total     int64
	scannedAt time.Time
	fullUntil time.Time
}

// Refused is how many reservations have been refused because a spool was full.
func (b *Budget) Refused() uint64 {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.refused
}

// Reserve accounts for a size-byte segment in dir. It returns an error wrapping
// ErrBackpressure when the segment does not fit under maxBytes.
func (b *Budget) Reserve(dir string, size, maxBytes int64) error {
	b.mu.Lock()
	defer b.mu.Unlock()

	if b.dirs == nil {
		b.dirs = map[string]*dirUsage{}
	}
	u := b.dirs[dir]
	if u == nil {
		u = &dirUsage{}
		b.dirs[dir] = u
	}
	now := time.Now()
	if now.Sub(u.scannedAt) >= rescanInterval || u.total+size > maxBytes {
		full := now.Before(u.fullUntil) && u.total+size > maxBytes
		if !full {
			total, err := evictUntilFits(dir, size, maxBytes)
			if err != nil {
				return err
			}
			u.total, u.scannedAt = total, now
			if full = total+size > maxBytes; full {
				u.fullUntil = now.Add(rescanInterval)
			}
		}
		if full {
			b.refused++
			return fmt.Errorf("%w (%s holds %d bytes, bound %d, %s)",
				ErrBackpressure, dir, u.total, maxBytes, MaxMBEnv)
		}
	}
	u.total += size
	return nil
}

// evictUntilFits returns the spool's byte count after evicting what the bound needs and
// the checkpoint allows.
func evictUntilFits(dir string, size, maxBytes int64) (int64, error) {
	total, err := totalSpoolBytes(dir)
	if err != nil || total+size <= maxBytes {
		return total, err
	}
	cp, err := LoadCheckpoint(dir)
	if err != nil || !cp.HasAcked() {
		return total, nil // nothing acknowledged: nothing may go
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return total, fmt.Errorf("spool: read dir %s: %w", dir, err)
	}
	var names []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".jsonl") {
			names = append(names, e.Name())
		}
	}
	sort.Strings(names)
	for _, name := range names {
		path := filepath.Join(dir, name)
		if total+size <= maxBytes-maxBytes/10 || seqFromPath(path) > cp.LastAckSeq() {
			break
		}
		if _, partly := partlyAcked(path, cp); partly {
			break
		}
		info, err := os.Lstat(path)
		if err != nil {
			continue // the forwarder reclaimed it first
		}
		if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			break
		}
		total -= info.Size()
	}
	return total, nil
}
