package spool

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// tmpGrace is how old a .jsonl.tmp must be before recovery treats it as a
// crashed writer's and removes it; younger ones may belong to a live writer.
const tmpGrace = 5 * time.Minute

// checkpointFile is the name of the checkpoint JSON file within the spool dir.
const checkpointFile = "checkpoint.json"

// neverAckedSentinel is stored in LastAckSeq when no events have ever been
// acknowledged.  It is distinct from 0 so that segment 0 is not mistakenly
// treated as already-consumed on a brand-new spool.
const neverAckedSentinel = ^uint64(0) // math.MaxUint64

// checkpointData is the on-disk JSON representation of a Checkpoint.
type checkpointData struct {
	LastAckSeq    uint64 `json:"last_ack_seq"`
	LastAckOffset int64  `json:"last_ack_offset"`
	// Initialized is false for a never-written checkpoint file; once any
	// Advance call succeeds, it is set to true and persisted.
	Initialized bool `json:"initialized"`
}

// Checkpoint tracks which events have been acknowledged by downstream
// consumers. It is stored as a JSON file and updated atomically via rename.
type Checkpoint struct {
	dir  string
	data checkpointData
}

// LoadCheckpoint reads the checkpoint file from dir. If no file exists, a
// fresh checkpoint (no events acknowledged) is returned.
func LoadCheckpoint(dir string) (*Checkpoint, error) {
	cp := &Checkpoint{
		dir: dir,
		// Sentinel: no events ever acknowledged.  Using neverAckedSentinel
		// means no segment seq number can equal it (seqNum is a monotonically
		// increasing uint64 starting from 0, but we never write 2^64-1 segments
		// in practice).
		data: checkpointData{LastAckSeq: neverAckedSentinel},
	}
	path := filepath.Join(dir, checkpointFile)

	raw, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return cp, nil
		}
		return nil, fmt.Errorf("spool: read checkpoint %s: %w", path, err)
	}

	if jsonErr := json.Unmarshal(raw, &cp.data); jsonErr != nil {
		return nil, fmt.Errorf("spool: parse checkpoint %s: %w", path, jsonErr)
	}
	// An older version wrote no Initialized field, so the stored LastAckSeq decides. A file
	// without one, or with the sentinel, acknowledges nothing.
	cp.data.Initialized = cp.data.LastAckSeq != neverAckedSentinel
	return cp, nil
}

// ErrCheckpointMoved is returned by Advance when the checkpoint on disk is already past the
// new position: another forwarder drains the same directory. Restart to read from there.
var ErrCheckpointMoved = errors.New(
	"spool: the checkpoint on disk is ahead; another forwarder drains this spool")

// Advance atomically updates the checkpoint to (seq, offset). It never moves it back: a
// writer numbers new events above the checkpoint, so one moved back gives them numbers a
// faster forwarder has already passed, and they are never sent. The check and the rename are
// two steps, so where forwarders cannot lock the spool this narrows the race, no more.
// It writes to a .tmp file then renames into place — the only atomic
// primitive used in the spool.
func (cp *Checkpoint) Advance(seq uint64, offset int64) error {
	if disk, err := LoadCheckpoint(cp.dir); err == nil && disk.HasAcked() &&
		(disk.LastAckSeq() > seq || disk.LastAckSeq() == seq && disk.LastAckOffset() > offset) {
		return fmt.Errorf("%w (at segment %d, not %d)", ErrCheckpointMoved, disk.LastAckSeq(), seq)
	}
	cp.data.LastAckSeq = seq
	cp.data.LastAckOffset = offset
	cp.data.Initialized = true

	raw, err := json.Marshal(cp.data)
	if err != nil {
		return fmt.Errorf("spool: marshal checkpoint: %w", err)
	}

	dstPath := filepath.Join(cp.dir, checkpointFile)
	tmpPath := dstPath + ".tmp"

	f, err := os.OpenFile(tmpPath, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return fmt.Errorf("spool: open checkpoint tmp: %w", err)
	}
	if _, err := f.Write(raw); err != nil {
		_ = f.Close()
		return fmt.Errorf("spool: write checkpoint tmp: %w", err)
	}
	// fdatasyncFile flushes data pages to stable storage before the rename so
	// the checkpoint survives a power failure between the write and the rename.
	// This closes the crash-safety gap where the kernel may defer writeback
	// past the rename commit point.  The implementation is platform-specific
	// (syscall.Fdatasync on Linux; f.Sync elsewhere — see checkpoint_sync_*.go).
	if err := fdatasyncFile(f); err != nil {
		_ = f.Close()
		return fmt.Errorf("spool: fdatasync checkpoint tmp: %w", err)
	}
	if err := f.Close(); err != nil {
		return fmt.Errorf("spool: close checkpoint tmp: %w", err)
	}
	// Atomic rename — the ONLY commit primitive in the spool.
	if err := os.Rename(tmpPath, dstPath); err != nil {
		return fmt.Errorf("spool: rename checkpoint: %w", err)
	}
	// The data was fdatasynced before the rename; fsync the directory so the rename itself
	// survives power loss. Reclaiming acknowledged segments depends on this being durable.
	if err := syncDirFn(cp.dir); err != nil {
		return fmt.Errorf("spool: checkpoint: %w", err)
	}
	return nil
}

// LastAckSeq returns the sequence number of the last acknowledged segment, or
// neverAckedSentinel if no segment has ever been acknowledged.
func (cp *Checkpoint) LastAckSeq() uint64 { return cp.data.LastAckSeq }

// HasAcked returns true if at least one Advance call has been made.
func (cp *Checkpoint) HasAcked() bool { return cp.data.Initialized }

// LastAckOffset returns the byte offset within the last acknowledged segment
// up to which events have been consumed.
func (cp *Checkpoint) LastAckOffset() int64 { return cp.data.LastAckOffset }

// partlyAcked reports whether path is the checkpoint's segment with events after the
// acknowledged offset, and where to resume reading it. That is the offset, if it ends a line
// of this file. An earlier version counted an event that ends in \r one byte short, so its
// offset can lie inside a line, never past what was sent: reading then resumes at the start
// of that line, which may send events twice but skips none.
//
// A segment that exists but cannot be read counts as partly acknowledged: nobody can tell,
// so it is kept, and the reader stops at it with the error. The Python writer has the same
// rule (_partly_acked in novafabric.collector_cffi.spool); testdata/format_cases.json holds
// the cases both are tested on.
func partlyAcked(path string, cp *Checkpoint) (resume int64, ok bool) {
	off := cp.LastAckOffset()
	if !cp.HasAcked() || seqFromPath(path) != cp.LastAckSeq() || off <= 0 {
		return 0, false
	}
	info, err := os.Stat(path)
	if err != nil {
		return off, !errors.Is(err, fs.ErrNotExist)
	}
	if info.Size()-headerSize <= off {
		return 0, false
	}
	f, err := os.Open(path)
	if err != nil {
		return off, !errors.Is(err, fs.ErrNotExist)
	}
	defer f.Close()
	before := make([]byte, min(off, maxLineBytes+1))
	start := off - int64(len(before))
	if _, err := f.ReadAt(before, headerSize+start); err != nil {
		return off, true
	}
	if nl := bytes.LastIndexByte(before, '\n'); nl >= 0 {
		return start + int64(nl) + 1, true
	}
	return 0, true
}

// recoverSegments scans dir and returns the paths of all fully committed
// .jsonl segment files, sorted by sequence number.  Any .jsonl.tmp files
// are discarded (logged at WARN level for each one) — they represent
// incomplete writes from a prior process that crashed before committing.
func recoverSegments(dir string) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("spool: read spool dir %s: %w", dir, err)
	}

	var segments []string
	for _, e := range entries {
		name := e.Name()
		if strings.HasSuffix(name, ".jsonl.tmp") {
			fullPath := filepath.Join(dir, name)
			// Review go-collector-ts-packages-04: a writer in another process holds
			// its temp file for milliseconds between write and rename; deleting it
			// on every forwarder restart lost that event silently. Only a temp file
			// older than tmpGrace is a crashed writer's.
			if info, statErr := e.Info(); statErr == nil && time.Since(info.ModTime()) < tmpGrace {
				continue
			}
			// A temp that finished writing (header WriteComplete=1, fsynced) whose rename a
			// power loss did not persist holds an acknowledged-to-the-writer event: promote it
			// (review go-collector-ts-packages-16). Never over an existing segment.
			if promoted, ok := promoteCompleteTmp(dir, fullPath); ok {
				segments = append(segments, promoted)
				continue
			}
			// Incomplete segment from a crashed writer — discard it.
			slog.Warn("spool: discarding incomplete segment from crashed writer",
				"path", fullPath)
			if rmErr := os.Remove(fullPath); rmErr != nil {
				slog.Warn("spool: failed to remove incomplete segment",
					"path", fullPath, "error", rmErr)
			}
			continue
		}
		if strings.HasSuffix(name, ".jsonl") {
			segments = append(segments, filepath.Join(dir, name))
		}
	}

	// Sort by filename, which sorts by sequence number (zero-padded 20-digit format).
	sort.Strings(segments)
	return segments, nil
}

// setHeaderSeq rewrites and syncs the sequence in a segment file's header.
func setHeaderSeq(path string, seq uint64) error {
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		return err
	}
	var b [8]byte
	binary.LittleEndian.PutUint64(b[:], seq)
	_, err = f.WriteAt(b[:], 4)
	if err == nil {
		err = f.Sync()
	}
	return errors.Join(err, f.Close())
}

// completeTmpHeader returns the header of a .jsonl.tmp file whose writer finished writing the
// event but may not have committed it; false for a half-written or unreadable one.
func completeTmpHeader(path string) (segmentHeader, bool) {
	f, err := os.Open(path)
	if err != nil {
		return segmentHeader{}, false
	}
	defer f.Close()
	var buf [headerSize]byte
	if _, err := io.ReadFull(f, buf[:]); err != nil {
		return segmentHeader{}, false
	}
	hdr, err := decodeHeader(buf)
	return hdr, err == nil && hdr.WriteComplete == 1
}

// UncommittedEvents counts the temp files in dir that hold a complete event. Its writer is
// about to commit it, or was killed first; recovery promotes the file once it is older than
// tmpGrace. Until then a drain does not send it, so a spool that holds one is not drained.
func UncommittedEvents(dir string) (int, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return 0, fmt.Errorf("spool: list %s: %w", dir, err)
	}
	n := 0
	for _, e := range entries {
		if !strings.HasSuffix(e.Name(), ".jsonl.tmp") {
			continue
		}
		if _, ok := completeTmpHeader(filepath.Join(dir, e.Name())); ok {
			n++
		}
	}
	return n, nil
}

// promoteCompleteTmp renames a completed <seq>[.pid].jsonl.tmp to <seq>.jsonl and returns the
// new path. It reports false (leaving the file for the caller to discard) when the header is
// unreadable, the writer had not finished, the sequence in the header disagrees with the
// name, or a committed segment with that sequence already exists.
//
// A sequence the checkpoint has reached would be skipped by the reader and then deleted as
// acknowledged, so such a segment is given a new one above the checkpoint and every committed
// segment. If it had been forwarded after all, it is sent twice (delivery is at least once).
func promoteCompleteTmp(dir, tmpPath string) (string, bool) {
	hdr, ok := completeTmpHeader(tmpPath)
	if !ok {
		return "", false
	}
	base := filepath.Base(tmpPath)
	if seqFromPath(strings.SplitN(base, ".", 2)[0]) != hdr.Seq {
		return "", false
	}
	cp, err := LoadCheckpoint(dir)
	if err != nil {
		return "", false
	}
	seq, renumber := hdr.Seq, cp.HasAcked() && hdr.Seq <= cp.LastAckSeq()
	if renumber {
		seq = cp.LastAckSeq() + 1
	}
	var dst string
	for {
		if renumber {
			if err := setHeaderSeq(tmpPath, seq); err != nil {
				slog.Warn("spool: could not renumber a completed temp segment", "path", tmpPath, "error", err)
				return "", false
			}
		}
		dst = filepath.Join(dir, fmt.Sprintf("%020d.jsonl", seq))
		// link(2) fails if dst exists, where rename(2) would replace a committed segment.
		err := os.Link(tmpPath, dst)
		if err == nil {
			break
		}
		if !renumber || !errors.Is(err, fs.ErrExist) {
			return "", false
		}
		seq++
	}
	_ = os.Remove(tmpPath)
	if err := syncDirFn(dir); err != nil {
		slog.Warn("spool: promoted a completed temp segment but the directory fsync failed",
			"path", dst, "error", err)
	}
	slog.Warn("spool: promoted a completed temp segment whose rename was not persisted", "path", dst)
	return dst, true
}
