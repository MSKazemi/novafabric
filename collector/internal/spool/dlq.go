package spool

// dlq.go — file-based dead-letter queue (A-3).
//
// When the spool is under backpressure and an event would be silently dropped,
// the DLQ writes it to a JSON-lines file under NOVA_DLQ_DIR (default:
// <spool_dir>/dlq/).  Events in the DLQ can be read back with DLQ.Replay; there is no
// command-line subcommand that re-injects them.
//
// Design constraints:
//   - No kernel locks; writes are guarded by a sync.Mutex within the process.
//   - One DLQ file per day (rotated by UTC date) to keep replay manageable.
//   - The DLQ never blocks the caller, but it reports a failed write: Write returns the
//     error so the spool counts the event as lost, not as preserved (review
//     go-collector-ts-packages-11). The spool still treats it as non-fatal.
//   - DLQ events are raw JSON bytes (same schema as spool events).

import (
	"bufio"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// DLQ is a file-based dead-letter queue for dropped collector events.
// All methods are goroutine-safe.
type DLQ struct {
	dir string
	mu  sync.Mutex
	f   *os.File
	day string // current log date (YYYY-MM-DD); triggers rotation
}

// NewDLQ creates a DLQ rooted at dir.  The directory is created if it does
// not exist.
func NewDLQ(dir string) (*DLQ, error) {
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return nil, fmt.Errorf("dlq: create dir %s: %w", dir, err)
	}
	return &DLQ{dir: dir}, nil
}

// Write appends eventJSON (a single JSON object without embedded newlines) to
// the current DLQ file and fsyncs it.  The file is rotated daily (UTC).
//
// It returns the error of a failed open, write or sync: the event is then NOT in the DLQ,
// and the caller must not count it as preserved.
func (d *DLQ) Write(eventJSON []byte) error {
	d.mu.Lock()
	defer d.mu.Unlock()

	today := time.Now().UTC().Format("2006-01-02")
	if err := d.ensureFile(today); err != nil {
		slog.Warn("dlq: could not open DLQ file; dropping event", "error", err, "date", today)
		return fmt.Errorf("dlq: open: %w", err)
	}

	// After a failure the file may end part way through a line. Closing it makes the next
	// Write reopen it and end that line first.
	stored := false
	defer func() {
		if !stored {
			_ = d.f.Close()
			d.f = nil
		}
	}()

	w := bufio.NewWriter(d.f)
	if _, err := w.Write(eventJSON); err != nil {
		slog.Warn("dlq: write failed", "error", err)
		return fmt.Errorf("dlq: write: %w", err)
	}
	if err := w.WriteByte('\n'); err != nil {
		slog.Warn("dlq: write newline failed", "error", err)
		return fmt.Errorf("dlq: write newline: %w", err)
	}
	if err := w.Flush(); err != nil {
		slog.Warn("dlq: flush failed", "error", err)
		return fmt.Errorf("dlq: flush: %w", err)
	}
	if err := d.f.Sync(); err != nil {
		slog.Warn("dlq: sync failed", "error", err)
		return fmt.Errorf("dlq: sync: %w", err)
	}
	stored = true
	return nil
}

// Size returns the total bytes across all DLQ files in the directory.
// Returns 0 if the directory cannot be read.
func (d *DLQ) Size() (int64, error) {
	entries, err := os.ReadDir(d.dir)
	if err != nil {
		return 0, fmt.Errorf("dlq: read dir %s: %w", d.dir, err)
	}
	var total int64
	for _, e := range entries {
		if info, err := e.Info(); err == nil {
			total += info.Size()
		}
	}
	return total, nil
}

// Replay reads all events from all DLQ files in chronological order and
// calls fn for each raw JSON-encoded event.  fn should return nil to
// continue; returning an error stops replay and that error is returned.
//
// A file that cannot be opened is skipped and the rest are still replayed; the returned
// error then names each skipped file, so nil means every file was replayed.
func (d *DLQ) Replay(fn func([]byte) error) error {
	d.mu.Lock()
	entries, err := os.ReadDir(d.dir)
	d.mu.Unlock()

	if err != nil {
		return fmt.Errorf("dlq: replay: read dir %s: %w", d.dir, err)
	}

	var skipped []error
	for _, entry := range entries {
		if entry.IsDir() {
			continue
		}
		path := filepath.Join(d.dir, entry.Name())
		err := replayFile(path, fn)
		if errors.Is(err, errFileSkipped) {
			slog.Warn("dlq: replay: cannot open file; skipping", "path", path, "error", err)
			skipped = append(skipped, err)
			continue
		}
		if err != nil {
			return errors.Join(append(skipped, err)...)
		}
	}
	return errors.Join(skipped...)
}

// Close flushes and closes the current DLQ file.
func (d *DLQ) Close() error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.f != nil {
		err := d.f.Close()
		d.f = nil
		d.day = ""
		return err
	}
	return nil
}

// ensureFile opens or rotates the DLQ file for today.  Must be called with
// d.mu held.
func (d *DLQ) ensureFile(today string) error {
	if d.f != nil && d.day == today {
		return nil // current file is correct
	}
	// Rotate: close old file.
	if d.f != nil {
		_ = d.f.Close()
		d.f = nil
	}
	path := filepath.Join(d.dir, fmt.Sprintf("dlq-%s.jsonl", today))
	f, err := OpenRegular(path, os.O_CREATE|os.O_APPEND|os.O_RDWR, 0o640)
	if err != nil {
		return fmt.Errorf("dlq: open %s: %w", path, err)
	}
	if err := endTornLine(f); err != nil {
		_ = f.Close()
		return fmt.Errorf("dlq: end the torn line in %s: %w", path, err)
	}
	d.f = f
	d.day = today
	return nil
}

// endTornLine appends a newline to a non-empty file that does not end in one: a write cut
// short by a full disk or a crash would otherwise swallow the next event into its line.
func endTornLine(f *os.File) error {
	info, err := f.Stat()
	if err != nil || info.Size() == 0 {
		return err
	}
	var last [1]byte
	if _, err := f.ReadAt(last[:], info.Size()-1); err != nil {
		return err
	}
	if last[0] == '\n' {
		return nil
	}
	_, err = f.Write([]byte{'\n'})
	return err
}

// errFileSkipped marks a DLQ file replay could not open, so none of its events were read.
var errFileSkipped = errors.New("dlq: replay: file skipped")

// replayFile streams events from a single DLQ JSON-lines file.
func replayFile(path string, fn func([]byte) error) error {
	f, err := OpenRegular(path, os.O_RDONLY, 0)
	if err != nil {
		return fmt.Errorf("%w: %w", errFileSkipped, err)
	}
	defer f.Close()

	scanner := newEventScanner(f)
	for scanner.Scan() {
		line := scanner.Bytes()
		if len(line) == 0 {
			continue
		}
		cp := make([]byte, len(line))
		copy(cp, line)
		if err := fn(cp); err != nil {
			return err
		}
	}
	return scanner.Err()
}
