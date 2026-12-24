// Package spool provides a durable, crash-safe on-disk event queue for the
// NovaFabric collector tier.  It is designed for high-throughput append
// workloads on HPC compute nodes where kernel-level locking primitives are
// unavailable or unreliable.
//
// # Design constraints
//
// The only atomic commit primitive in this package is os.Rename.  The package
// never calls flock, mmap, fcntl, syscall.Flock, F_SETLK, F_SETLK64,
// LOCK_EX, or any equivalent kernel lock.
//
// Crash recovery: a staged file (see StagedName) that is older than tmpGrace at
// startup was left by a process that crashed before committing. A complete event
// is committed then; a half-written one is discarded.
// Fully committed .jsonl segments survive restarts.
//
// Backpressure: when an event would take the spool over maxBytes, Write evicts
// the oldest acknowledged segments.  If that does not make room, the write is
// refused with ErrBackpressure and counted (SpoolStats.RefusedWrites).
package spool

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

// ErrBackpressure is returned by Write when the spool is full and eviction
// cannot free enough space.
var ErrBackpressure = fmt.Errorf("spool: backpressure — spool full, event dropped")

// maxLineBytes is the largest line the readers (spool and DLQ replay) will scan. It is
// explicit because bufio.Scanner's default token limit is 64 KiB: a longer line made the
// whole segment unreadable and the checkpoint then advanced past it (review
// go-collector-ts-packages-06).
const maxLineBytes = 1 << 20

// publishHeadroom is what a writer leaves free below NATS' default max_payload (1 MiB) for
// the headers the forwarder adds, which the server counts as payload. An event without that
// room was spooled but never published, and the forwarder stopped at it on every restart.
const publishHeadroom = 4 << 10

// MaxEventBytes is the largest single event a Write accepts.
const MaxEventBytes = maxLineBytes - publishHeadroom

// maxBatchBytes bounds the memory a ReadBatch takes, however large a segment is.
// eventOverhead is what an event costs there besides its bytes: a segment of nothing but
// newlines holds a billion empty events per GiB.
const (
	maxBatchBytes = 16 << 20
	eventOverhead = 64
	maxEventCost  = maxLineBytes + eventOverhead
)

// ErrStopDrain is what a drain callback returns to end the drain before the event it was
// given. That is no failure: the events before it are committed.
var ErrStopDrain = errors.New("spool: drain stopped by its caller")

// ErrEventTooLarge is returned by Write for an event over MaxEventBytes. The event is not
// spooled; the writer can count the rejection.
var ErrEventTooLarge = fmt.Errorf("spool: event exceeds %d bytes, rejected", MaxEventBytes)

// ErrEmbeddedNewline is returned for an event with a newline inside it. A segment holds one
// event per line, so the reader would deliver it as several broken events.
var ErrEmbeddedNewline = errors.New("spool: event has an embedded newline, rejected")

// CheckEvent returns eventJSON as a writer may store it: one trailing newline is removed
// (the writer adds its own), and an event that is too large or still holds a newline is
// refused.
func CheckEvent(eventJSON []byte) ([]byte, error) {
	eventJSON = bytes.TrimSuffix(eventJSON, []byte("\n"))
	if len(eventJSON) > MaxEventBytes {
		return nil, ErrEventTooLarge
	}
	if bytes.IndexByte(eventJSON, '\n') >= 0 {
		return nil, ErrEmbeddedNewline
	}
	return eventJSON, nil
}

// newEventScanner returns a line scanner that accepts lines up to maxLineBytes and yields
// each line without its newline, byte for byte. bufio.ScanLines also drops a \r before the
// newline: the event was not sent as written, and the offset after it came out short.
func newEventScanner(r io.Reader) *bufio.Scanner {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64<<10), maxLineBytes+1)
	sc.Split(func(data []byte, atEOF bool) (int, []byte, error) {
		if i := bytes.IndexByte(data, '\n'); i >= 0 {
			return i + 1, data[:i], nil
		}
		if atEOF && len(data) > 0 {
			return len(data), data, nil
		}
		return 0, nil, nil
	})
	return sc
}

// SpoolMetrics is the interface that spool uses to report operational metrics.
// Implementations are expected to be goroutine-safe.
type SpoolMetrics interface {
	// IncDroppedSegments increments nova_spool_dropped_segments_total by 1.
	IncDroppedSegments()
	// SetSegmentCount sets the current segment count gauge.
	SetSegmentCount(n int)
	// SetTotalBytes sets the current spool-size-in-bytes gauge.
	SetTotalBytes(b int64)
	// SetOldestEventAge sets the duration since the oldest unacknowledged
	// event was written.
	SetOldestEventAge(d time.Duration)
	// IncDLQEvents increments nova_collector_dlq_events_total by 1.
	// Called when an event was STORED in the dead-letter queue (A-3).
	IncDLQEvents()
}

// DLQDropCounter is an optional extension of SpoolMetrics: a metrics sink that implements it
// is told about an event the dead-letter queue failed to store (the event is lost). Optional
// so existing SpoolMetrics implementations keep compiling.
type DLQDropCounter interface {
	IncDLQDropped()
}

// SpoolStats is a point-in-time snapshot of spool state.
type SpoolStats struct {
	SegmentCount   int
	TotalBytes     int64
	OldestEventAge time.Duration
	// RefusedWrites counts the writes this Spool refused because it was full.
	RefusedWrites uint64
}

// Spool is a durable on-disk event queue.  A single Spool must not be shared
// across processes; use separate spool directories per writer process.
type Spool struct {
	dir        string
	maxBytes   int64
	mu         sync.Mutex
	seqNum     uint64
	checkpoint *Checkpoint
	metrics    SpoolMetrics
	refused    uint64

	// dlq is the optional dead-letter queue (A-3).  When non-nil, events that
	// would otherwise be silently dropped under backpressure are routed here.
	dlq *DLQ

	// readSegments is the sorted list of committed segments (file names in dir)
	// eligible for reading.  It is extended by Write and trimmed by Commit.
	readSegments []string

	// readIdx is the index of the segment currently being drained.
	readIdx int

	// readOffset is the byte offset (past the header) within readSegments[readIdx].
	readOffset int64

	// pending holds, for each event of the last ReadBatch not yet committed, the
	// checkpoint position that acknowledges everything up to and including it.
	pending []position

	// stoppedForSize: see StoppedForSize.
	stoppedForSize bool

	// maxFiles: see WithMaxFiles.
	maxFiles int
}

// Option changes how NewSpool opens a spool.
type Option func(*Spool)

// WithMaxFiles makes the reader refuse a directory of more than n entries (ErrTooManyFiles)
// instead of listing it to the end. It is for a directory that belongs to somebody else. The
// default, 0, is no limit.
func WithMaxFiles(n int) Option {
	return func(s *Spool) { s.maxFiles = n }
}

// position is a place in the spool just after an event.
type position struct {
	seq    uint64
	offset int64
	// segmentEnd: nothing follows in that segment, so acknowledging it frees the file.
	segmentEnd bool
}

// NewSpool opens or creates a spool rooted at dir.  maxBytes is the soft
// upper bound on total spool size. metrics may be nil: nothing is then counted.
func NewSpool(dir string, maxBytes int64, metrics SpoolMetrics, opts ...Option) (*Spool, error) {
	s := &Spool{dir: dir, maxBytes: maxBytes, metrics: metrics}
	for _, opt := range opts {
		opt(s)
	}
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return nil, fmt.Errorf("spool: create dir %s: %w", dir, err)
	}

	cp, err := LoadCheckpoint(dir)
	if err != nil {
		return nil, err
	}

	// Recover committed segments; discard incomplete .tmp files.
	segments, err := recoverSegments(dir, s.maxFiles)
	if err != nil {
		return nil, err
	}

	// Determine the next sequence number.
	var seqNum uint64
	for _, seg := range segments {
		if seq := seqFromPath(seg); seq >= seqNum {
			seqNum = seq + 1
		}
	}

	// Acknowledged segments are removed, so the files alone do not say how far the
	// numbers went: never write at or below the checkpoint, which the reader skips.
	if cp.HasAcked() && seqNum <= cp.LastAckSeq() {
		seqNum = cp.LastAckSeq() + 1
	}

	// Find the first segment that has NOT been fully acknowledged.
	// If no segment has ever been acknowledged (fresh spool), start from 0.
	readIdx := 0
	var readOffset int64
	if cp.HasAcked() {
		for i, seg := range segments {
			if offset, ok := partlyAcked(filepath.Join(dir, seg), cp); ok {
				readIdx, readOffset = i, offset
				break
			}
			if seqFromPath(seg) > cp.LastAckSeq() {
				readIdx = i
				break
			}
			readIdx = i + 1
		}
		if readIdx > len(segments) {
			readIdx = len(segments)
		}
	}

	s.seqNum, s.checkpoint = seqNum, cp
	s.readSegments, s.readIdx, s.readOffset = segments, readIdx, readOffset
	// A process killed between saving the checkpoint and removing what it covers left those
	// segments. Commit removes them only after the next event, which a full disk cannot take.
	if cp.HasAcked() {
		s.reclaimAcknowledgedLocked(position{seq: cp.LastAckSeq(), segmentEnd: true})
	}
	return s, nil
}

// SetDLQ attaches a dead-letter queue (A-3) to the spool.  When set, events
// that would be silently dropped under backpressure are written to the DLQ
// instead.  Must be called before any Write.
func (s *Spool) SetDLQ(dlq *DLQ) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.dlq = dlq
}

// routeToDLQ sends an event the spool cannot hold to the dead-letter queue, if one is
// attached. Only an event the DLQ really stored counts as a DLQ event; one it failed to
// store is logged and counted as lost (review go-collector-ts-packages-11).
func (s *Spool) routeToDLQ(eventJSON []byte, reason string) {
	if s.dlq == nil {
		return
	}
	if err := s.dlq.Write(eventJSON); err != nil {
		slog.Warn("spool: event lost: the DLQ could not store it", "reason", reason, "error", err)
		if c, ok := s.metrics.(DLQDropCounter); ok {
			c.IncDLQDropped()
		}
		return
	}
	if s.metrics != nil {
		s.metrics.IncDLQEvents()
	}
	slog.Debug("spool: event routed to DLQ", "reason", reason, "size", len(eventJSON))
}

// Write appends eventJSON (a single JSON object without embedded newlines) to
// a new segment and commits it atomically.
//
// Write is goroutine-safe.  When a DLQ is attached (see SetDLQ) and the spool
// is full, the event is written to the DLQ and ErrBackpressure is still
// returned so the caller knows the primary path was bypassed.  Without a DLQ
// the event is silently dropped (legacy behaviour).
//
// An event CheckEvent refuses is not spooled and does not reach the DLQ.
func (s *Spool) Write(eventJSON []byte) error {
	eventJSON, err := CheckEvent(eventJSON)
	if err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()

	// Enforce backpressure before writing: the new segment counts too.
	size := SegmentBytes(eventJSON)
	for {
		total, err := totalSpoolBytes(s.dir)
		if err != nil {
			slog.Warn("spool: failed to compute spool size", "error", err)
			break
		}
		if total+size <= s.maxBytes {
			break
		}
		if evErr := evictOldest(s.dir, s.checkpoint, s.metrics); evErr != nil {
			s.refused++
			slog.Debug("spool: full, event refused", "dir", s.dir,
				"bytes", total, "max_bytes", s.maxBytes, "refused_total", s.refused)
			s.routeToDLQ(eventJSON, "backpressure")
			return ErrBackpressure
		}
	}

	sw, err := newSegmentWriter(s.dir, s.seqNum)
	if err != nil {
		return err
	}
	if err := sw.writeEvent(eventJSON); err != nil {
		sw.abort()
		return err
	}
	if err := sw.commit(); err != nil {
		sw.abort()
		return err
	}

	committedPath := filepath.Join(s.dir, fmt.Sprintf("%020d.jsonl", s.seqNum))
	s.seqNum++
	s.readSegments = append(s.readSegments, filepath.Base(committedPath))
	s.updateMetrics()
	return nil
}

// ReadBatch returns up to maxEvents JSON-encoded events from the current read
// position, spanning as many committed segments as needed. It returns fewer, but at least
// one, when the events are large (maxBatchBytes); StoppedForSize then reports true.
//
// The caller must call Commit after successfully processing the returned
// events, at once or a few at a time.  ReadBatch is goroutine-safe.
func (s *Spool) ReadBatch(maxEvents int) ([][]byte, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	var results [][]byte
	s.pending, s.stoppedForSize = nil, false
	budget := int64(maxBatchBytes)
	warnings := warnLimit{}
	defer warnings.summarize("spool: more segments could not be read; see the warnings above")

	// Review go-collector-ts-packages-04: the resident forwarder never writes;
	// segments come from other processes, so look for new ones whenever the
	// known list is exhausted (names sort by sequence, so this is one listing).
	if s.readIdx >= len(s.readSegments) {
		s.rescanLocked()
	}

	for len(results) < maxEvents && s.readIdx < len(s.readSegments) {
		if budget < maxEventCost {
			s.stoppedForSize = true
			break
		}
		segPath := filepath.Join(s.dir, s.readSegments[s.readIdx])

		events, newOffset, end, err := readSegmentEvents(segPath, s.readOffset, maxEvents-len(results), budget)
		if err != nil {
			err = s.handleUnreadableLocked(segPath, err, &warnings)
			if err == nil {
				continue
			}
			if len(results) > 0 {
				break // deliver what came before it; the next call reports the failure
			}
			return nil, err
		}

		results = append(results, events...)
		seq, offset := seqFromPath(segPath), s.readOffset
		for _, ev := range events {
			offset += int64(len(ev)) + 1 // +1 for the newline
			budget -= int64(len(ev)) + eventOverhead
			s.pending = append(s.pending, position{seq: seq, offset: offset})
		}

		if end {
			// Consumed the whole segment. One without events is acknowledged with the
			// event before it.
			if n := len(s.pending); n > 0 {
				s.pending[n-1] = position{seq: seq, offset: newOffset, segmentEnd: true}
			}
			s.readIdx++
			s.readOffset = 0
		} else {
			// Partial read within a segment; stay on this segment.
			s.readOffset = newOffset
		}
	}

	return results, nil
}

// StoppedForSize reports whether the last ReadBatch returned fewer events than it was asked
// for because they are large, so that there are more to read now.
func (s *Spool) StoppedForSize() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.stoppedForSize
}

// warnLimit logs the first few warnings of one operation and counts the others. A job can
// fill its spool with a million files that each earn one, and its drain's log is root's.
type warnLimit struct{ n int }

const maxWarnings = 5

func (w *warnLimit) warn(msg string, args ...any) {
	if w.n++; w.n <= maxWarnings {
		slog.Warn(msg, args...)
	}
}

func (w *warnLimit) summarize(msg string) {
	if w.n > maxWarnings {
		slog.Warn(msg, "not_logged", w.n-maxWarnings)
	}
}

// unreadableSuffix ends the name of a segment the reader set aside. It does not end in
// ".jsonl", so no reader, writer or eviction treats the file as a segment; its bytes do
// count toward the spool's size bound (totalSpoolBytes), which is what limits how many
// there can be. Nothing deletes one: it holds events the destination never stored.
const unreadableSuffix = ".unreadable"

// SetAsideSegments counts the segments in dir that a reader set aside. Their
// events were never forwarded, so a spool that holds one is not drained. More than maxFiles
// entries (0: no limit) are an error.
func SetAsideSegments(dir string, maxFiles int) (int, error) {
	n := 0
	err := eachEntry(dir, maxFiles, func(e fs.DirEntry) {
		if strings.HasSuffix(e.Name(), unreadableSuffix) {
			n++
		}
	})
	if err != nil {
		return 0, fmt.Errorf("spool: list %s: %w", dir, err)
	}
	return n, nil
}

// handleUnreadableLocked deals with the segment at readIdx that could not be read. A nil
// result means the segment is out of the read list and the caller may go on. Caller holds
// s.mu.
//
// Only a segment whose content this reader cannot take (a header it does not know, a line
// over maxLineBytes) is set aside: reading it again would not help. An error from opening
// or reading the file (permissions, a failing disk) says nothing about the content, so the
// file stays a segment, the checkpoint does not pass it, and the error is returned.
func (s *Spool) handleUnreadableLocked(segPath string, readErr error, w *warnLimit) error {
	var ioErr *fs.PathError
	if errors.As(readErr, &ioErr) && !errors.Is(readErr, fs.ErrNotExist) {
		return fmt.Errorf("spool: segment %s cannot be read; it is kept, and nothing after it is read: %w",
			segPath, readErr)
	}
	if err := s.setAsideLocked(segPath, readErr, w); err != nil {
		return err
	}
	if s.metrics != nil {
		s.metrics.IncDroppedSegments() // its events are not forwarded: count it
	}
	return nil
}

// setAsideLocked takes the segment at readIdx out of the read list and renames it to
// <segment>.<unix-nanos>.unreadable, where it stays for an operator. Removing it from the
// list keeps the rescan floor below its sequence, so a writer that reuses the freed name is
// still read.
//
// A segment that cannot be renamed is not skipped: the next Commit of a later segment would
// delete it with the acknowledged ones. The error is returned instead. A segment that has
// already disappeared is only dropped from the list. Caller holds s.mu.
func (s *Spool) setAsideLocked(segPath string, readErr error, w *warnLimit) error {
	kept := fmt.Sprintf("%s.%d%s", segPath, time.Now().UnixNano(), unreadableSuffix)
	switch err := os.Rename(segPath, kept); {
	case err == nil:
		w.warn("spool: unreadable segment set aside, not forwarded",
			"path", kept, "error", readErr)
	case errors.Is(err, fs.ErrNotExist):
		w.warn("spool: segment disappeared before it was read", "path", segPath, "error", readErr)
	default:
		return fmt.Errorf("spool: segment %s is unreadable (%v) and cannot be set aside: %w",
			segPath, readErr, err)
	}
	s.readOffset = 0
	s.readSegments = append(s.readSegments[:s.readIdx], s.readSegments[s.readIdx+1:]...)
	return nil
}

// rescanLocked appends committed segments that appeared since the list was
// built — those with a sequence above every known segment and the checkpoint.
// Caller holds s.mu. A listing error is logged; the next ReadBatch retries.
func (s *Spool) rescanLocked() {
	floor := uint64(0)
	known := false
	if n := len(s.readSegments); n > 0 {
		floor, known = seqFromPath(s.readSegments[n-1]), true
	}
	if s.checkpoint.HasAcked() && (!known || s.checkpoint.LastAckSeq() > floor) {
		floor, known = s.checkpoint.LastAckSeq(), true
	}
	var fresh []string
	err := eachEntry(s.dir, s.maxFiles, func(e fs.DirEntry) {
		name := e.Name()
		if !strings.HasSuffix(name, ".jsonl") {
			return
		}
		if seq := seqFromPath(name); !known || seq > floor {
			fresh = append(fresh, name)
		}
	})
	if err != nil {
		slog.Warn("spool: rescan failed", "dir", s.dir, "error", err)
		return
	}
	sort.Strings(fresh)
	for _, name := range fresh {
		s.seqNum = max(s.seqNum, seqFromPath(name)+1)
	}
	s.readSegments = append(s.readSegments, fresh...)
}

// Commit marks the next n events of the last ReadBatch as acknowledged and
// advances the checkpoint past them.  Several calls may acknowledge one batch in
// order; an n above what is left acknowledges the rest.  n must be ≥ 0; passing 0
// is a no-op.
func (s *Spool) Commit(n int) error {
	s.mu.Lock()
	defer s.mu.Unlock()

	n = min(n, len(s.pending))
	if n <= 0 {
		return nil
	}
	pos := s.pending[n-1]
	err := s.checkpoint.Advance(pos.seq, pos.offset)
	if DiskFull(err) {
		// The acknowledged segments may be what fills the disk, and they were kept because
		// the checkpoint could not be written. The destination has their events, so they can
		// go first. The segment pos is in stays: a writer numbers its next event above the
		// segments it sees, and one numbered below pos would be skipped.
		s.reclaimAcknowledgedLocked(position{seq: pos.seq})
		err = s.checkpoint.Advance(pos.seq, pos.offset)
	}
	if err != nil {
		return err
	}
	s.pending = s.pending[n:]
	s.reclaimAcknowledgedLocked(pos)
	s.updateMetrics()
	return nil
}

// DiskFull reports whether err is a write refused for lack of space or quota.
func DiskFull(err error) bool {
	return errors.Is(err, syscall.ENOSPC) || errors.Is(err, syscall.EDQUOT)
}

// reclaimAcknowledgedLocked unlinks the segments that pos, the checkpoint, covers whole and
// trims them from the in-memory list. It runs after Advance has persisted the checkpoint,
// so a crash between the two leaves an acknowledged file the next start skips; Commit
// explains the one exception, a full disk.
// Without it every acknowledged segment stayed on disk until the directory reached max-bytes,
// each Write scanned all of them, and the list grew without bound (review
// go-collector-ts-packages-05). Only segments already consumed (index < readIdx) are
// removed; one acknowledged in part stays. Caller holds s.mu.
func (s *Spool) reclaimAcknowledgedLocked(pos position) {
	n := 0
	for n < s.readIdx {
		seq := seqFromPath(s.readSegments[n])
		if seq > pos.seq || seq == pos.seq && !pos.segmentEnd {
			break
		}
		n++
	}
	warnings := warnLimit{}
	defer warnings.summarize("spool: more acknowledged segments could not be removed")
	for _, name := range s.readSegments[:n] {
		path := filepath.Join(s.dir, name)
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			warnings.warn("spool: could not remove acknowledged segment", "path", path, "error", err)
		}
	}
	// Not a copy: that would take the memory of the whole list again for every commit. An
	// append that needs more room copies only what is left.
	clear(s.readSegments[:n])
	s.readSegments = s.readSegments[n:]
	s.readIdx -= n
}

// Stats returns a point-in-time snapshot of spool health.
func (s *Spool) Stats() SpoolStats {
	s.mu.Lock()
	defer s.mu.Unlock()

	total, _ := totalSpoolBytes(s.dir)
	count := 0
	entries, _ := os.ReadDir(s.dir)
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".jsonl") {
			count++
		}
	}

	var oldest time.Duration
	for _, seg := range s.readSegments[s.readIdx:] {
		if seqFromPath(seg) > s.checkpoint.LastAckSeq() {
			if info, err := os.Lstat(filepath.Join(s.dir, seg)); err == nil {
				oldest = time.Since(info.ModTime())
			}
			break
		}
	}

	return SpoolStats{
		SegmentCount:   count,
		TotalBytes:     total,
		OldestEventAge: oldest,
		RefusedWrites:  s.refused,
	}
}

// Close releases resources held by the Spool.  After Close the Spool must not
// be used.
func (s *Spool) Close() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return nil
}

// updateMetrics refreshes gauge metrics.  Must be called with s.mu held.
func (s *Spool) updateMetrics() {
	if s.metrics == nil {
		return
	}
	total, _ := totalSpoolBytes(s.dir)
	count := 0
	entries, _ := os.ReadDir(s.dir)
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".jsonl") {
			count++
		}
	}
	s.metrics.SetSegmentCount(count)
	s.metrics.SetTotalBytes(total)
}

// readSegmentEvents reads events (one per line, past the header) from a committed .jsonl
// file, starting at offset (0 = start of events). It stops after maxEvents, or when budget
// has no room for another line of maxLineBytes. It returns the events, the offset after
// them, and whether they reach the end of the segment.
func readSegmentEvents(path string, offset int64, maxEvents int, budget int64) ([][]byte, int64, bool, error) {
	f, err := OpenRegular(path, os.O_RDONLY, 0)
	if err != nil {
		return nil, 0, false, fmt.Errorf("spool: open segment %s: %w", path, err)
	}
	defer f.Close()

	var hdrBuf [headerSize]byte
	if _, err := io.ReadFull(f, hdrBuf[:]); err != nil {
		return nil, 0, false, fmt.Errorf("spool: read header from %s: %w", path, err)
	}
	hdr, err := decodeHeader(hdrBuf)
	if err != nil {
		return nil, 0, false, err
	}
	if hdr.WriteComplete != 1 {
		return nil, 0, false, fmt.Errorf("spool: segment %s is not committed (WriteComplete=0)", path)
	}
	info, err := f.Stat()
	if err != nil {
		return nil, 0, false, fmt.Errorf("spool: stat segment %s: %w", path, err)
	}
	size := info.Size() - headerSize

	var events [][]byte
	scanner := newEventScanner(io.NewSectionReader(f, headerSize+offset, max(size-offset, 0)))
	for offset < size && len(events) < maxEvents && budget >= maxEventCost {
		if !scanner.Scan() {
			if err := scanner.Err(); err != nil {
				return nil, 0, false, fmt.Errorf("spool: scan %s: %w", path, err)
			}
			offset = size // the file is shorter than it was a moment ago
			break
		}
		event := bytes.Clone(scanner.Bytes())
		events = append(events, event)
		offset += int64(len(event)) + 1 // +1 for the newline
		budget -= int64(len(event)) + eventOverhead
	}
	if offset >= size {
		return events, size, true, nil
	}
	return events, offset, false, nil
}
