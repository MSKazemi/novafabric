package spool

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

// tmpGrace is how old a staged file must be before recovery treats it as a
// crashed writer's and commits or removes it; younger ones may belong to a live writer.
const tmpGrace = 5 * time.Minute

// maxCheckpointBytes is more than any checkpoint holds (three short fields). It is what a
// reader takes into memory of a file it did not necessarily write.
const maxCheckpointBytes = 4 << 10

// openTmpFn opens the file a checkpoint is staged in; a variable so tests can fill the disk.
var openTmpFn = OpenRegular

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

	raw, err := readCheckpointFile(path)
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

func readCheckpointFile(path string) ([]byte, error) {
	f, err := OpenRegular(path, os.O_RDONLY, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	raw, err := io.ReadAll(io.LimitReader(f, maxCheckpointBytes+1))
	if err == nil && len(raw) > maxCheckpointBytes {
		err = fmt.Errorf("it is larger than %d bytes", maxCheckpointBytes)
	}
	return raw, err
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

	f, err := openTmpFn(tmpPath, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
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
	f, err := OpenRegular(path, os.O_RDONLY, 0)
	if err != nil {
		return off, !errors.Is(err, fs.ErrNotExist)
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return off, true
	}
	if info.Size()-headerSize <= off {
		return 0, false
	}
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

// recoverSegments scans dir and returns the names of all fully committed
// .jsonl segment files, sorted by sequence number. A complete event that a killed
// writer staged is committed first; a half-written one is deleted (both with a warning).
// With more than maxFiles entries (0: no limit) nothing is changed.
func recoverSegments(dir string, maxFiles int) ([]string, error) {
	// What crashed writers left is dealt with after the listing, which could otherwise
	// also return the segment that a staged file was renamed to.
	var segments, left []string
	err := eachEntry(dir, maxFiles, func(e fs.DirEntry) {
		name := e.Name()
		if isStaged(name) {
			// Review go-collector-ts-packages-04: a writer in another process holds
			// its temp file for milliseconds between write and rename; deleting it
			// on every forwarder restart lost that event silently. Only a temp file
			// older than tmpGrace is a crashed writer's.
			if info, statErr := e.Info(); statErr == nil && time.Since(info.ModTime()) >= tmpGrace {
				left = append(left, name)
			}
			return
		}
		if strings.HasSuffix(name, ".jsonl") {
			segments = append(segments, name)
		}
	})
	if err != nil {
		return nil, fmt.Errorf("spool: read spool dir %s: %w", dir, err)
	}

	warnings := warnLimit{}
	defer warnings.summarize("spool: more files that crashed writers left; see the warnings above")
	sort.Strings(left)
	for _, name := range left {
		if promoted := recoverStaged(dir, filepath.Join(dir, name), &warnings); promoted != "" {
			segments = append(segments, filepath.Base(promoted))
		}
	}

	// Sort by filename, which sorts by sequence number (zero-padded 20-digit format).
	sort.Strings(segments)
	return segments, nil
}

// recoverStaged commits the event a crashed writer staged at path and returns the new
// segment, or "" if there is none. It deletes a file only if it knows that its event is
// half-written or committed already; one it cannot read or commit now is kept for the next
// start.
func recoverStaged(dir, path string, w *warnLimit) string {
	hdr, complete, err := stagedHeader(path)
	if errors.Is(err, fs.ErrNotExist) {
		return "" // its writer has just committed it
	}
	if err == nil && !complete {
		w.warn("spool: discarding incomplete segment from crashed writer", "path", path)
		if rmErr := os.Remove(path); rmErr != nil {
			w.warn("spool: failed to remove incomplete segment", "path", path, "error", rmErr)
		}
		return ""
	}
	var dst string
	if err == nil {
		// A temp that finished writing (header WriteComplete=1, fsynced) whose rename a
		// power loss did not persist holds an acknowledged-to-the-writer event: promote it
		// (review go-collector-ts-packages-16). Never over an existing segment.
		dst, err = promoteStaged(dir, path, hdr, w)
	}
	if err != nil {
		w.warn("spool: could not commit the event a crashed writer left; it is kept, unsent",
			"path", path, "error", err)
		return ""
	}
	return dst
}

// setHeaderSeq rewrites and syncs the sequence in a segment file's header.
func setHeaderSeq(path string, seq uint64) error {
	f, err := OpenRegular(path, os.O_WRONLY, 0)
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

// stagedHeader reads the header of a staged file. complete is false for a half-written
// event. An error means that the file could not be read, or that its complete event has a
// format this version does not know.
func stagedHeader(path string) (hdr segmentHeader, complete bool, err error) {
	f, err := OpenRegular(path, os.O_RDONLY, 0)
	if err != nil {
		return segmentHeader{}, false, err
	}
	defer f.Close()
	var buf [headerSize]byte
	if _, err := io.ReadFull(f, buf[:]); err != nil {
		if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
			return segmentHeader{}, false, nil
		}
		return segmentHeader{}, false, err
	}
	if buf[12] != 1 {
		return segmentHeader{}, false, nil
	}
	hdr, err = decodeHeader(buf)
	return hdr, err == nil, err
}

// UncommittedEvents counts the staged files in dir that hold a complete event, or that
// cannot be read and so may hold one. The writer is about to commit it, or was killed first;
// recovery commits it once it is older than tmpGrace. Until then a drain does not send it, so
// a spool that holds one is not drained. More than maxFiles entries (0: no limit) are an error.
func UncommittedEvents(dir string, maxFiles int) (int, error) {
	n := 0
	err := eachEntry(dir, maxFiles, func(e fs.DirEntry) {
		if !isStaged(e.Name()) {
			return
		}
		_, complete, err := stagedHeader(filepath.Join(dir, e.Name()))
		if complete || (err != nil && !errors.Is(err, fs.ErrNotExist)) {
			n++
		}
	})
	if err != nil {
		return 0, fmt.Errorf("spool: list %s: %w", dir, err)
	}
	return n, nil
}

// promoteStaged commits the complete event at path as a segment and returns the segment's
// path, or "" if its writer had committed it before it was killed.
//
// The event gets the first free sequence from the one in its name. The header does not
// decide: a writer that was killed while it moved to another sequence left the two
// different. Another writer may have used the sequence since, and one the checkpoint has
// reached would be skipped by the reader and then deleted as acknowledged, so the search
// starts above the checkpoint. An event that had been forwarded after all is sent twice
// (delivery is at least once).
func promoteStaged(dir, path string, hdr segmentHeader, w *warnLimit) (string, error) {
	name, _, _ := strings.Cut(filepath.Base(path), ".")
	seq, err := strconv.ParseUint(name, 10, 64)
	if err != nil {
		seq = hdr.Seq
	}
	cp, err := LoadCheckpoint(dir)
	if err != nil {
		return "", err
	}
	if cp.HasAcked() && seq <= cp.LastAckSeq() {
		seq = cp.LastAckSeq() + 1
	}
	self, err := os.Lstat(path)
	if err != nil {
		return "", err
	}
	for ; ; seq++ {
		dst := filepath.Join(dir, fmt.Sprintf("%020d.jsonl", seq))
		if taken, err := os.Lstat(dst); err == nil {
			if os.SameFile(self, taken) {
				return "", os.Remove(path)
			}
			continue
		} else if !errors.Is(err, fs.ErrNotExist) {
			return "", err
		}
		if hdr.Seq != seq {
			if err := setHeaderSeq(path, seq); err != nil {
				return "", err
			}
			hdr.Seq = seq
		}
		// link(2) fails if dst exists, where rename(2) would replace a committed segment.
		if err := os.Link(path, dst); errors.Is(err, fs.ErrExist) {
			continue
		} else if err != nil {
			return "", err
		}
		_ = os.Remove(path)
		if err := syncDirFn(dir); err != nil {
			w.warn("spool: promoted a completed temp segment but the directory fsync failed",
				"path", dst, "error", err)
		}
		w.warn("spool: committed the event a crashed writer had staged", "path", dst)
		return dst, nil
	}
}
