package hpc

import (
	"errors"
	"fmt"
	"log/slog"
	"os"
	"time"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// envDLQDir is the environment variable that activates the dead-letter queue
// for the HPC leaf spool store (G-A3).  When set to a non-empty path, events
// dropped under backpressure are written to JSONL files under that directory
// instead of being silently lost.
const envDLQDir = "NOVA_DLQ_DIR"

// envSpoolMode is the environment variable IsSpoolMode reads. The leaf node no
// longer keeps a JetStream store, so nothing in the collector acts on it.
const envSpoolMode = "NOVAFABRIC_HPC_STORAGE"

// IsSpoolMode returns true if NOVAFABRIC_HPC_STORAGE is set to a non-empty
// value.
func IsSpoolMode() bool {
	return os.Getenv(envSpoolMode) != ""
}

// SpoolStore wraps a spool.Spool to present a thin file-based store interface.
//
// SpoolStore provides the Write/Drain/Close operations that the
// collector pipeline uses independently of NATS internals.
//
// When NOVA_DLQ_DIR is set, events dropped under backpressure are preserved
// in a file-based dead-letter queue at that path (G-A3).
type SpoolStore struct {
	sp     *spool.Spool
	dlq    *spool.DLQ
	dlqDir string
}

// NewSpoolStore creates a SpoolStore backed by the spool at dir.
// maxBytes is the backpressure threshold in bytes.
// metrics may be nil: nothing is counted, which also saves two listings of the directory for
// every commit.
//
// If the environment variable NOVA_DLQ_DIR is set to a non-empty path, a
// dead-letter queue is created at that path and attached to the spool so that
// events dropped under backpressure are preserved rather than silently lost
// (G-A3).  A DLQ initialisation failure is logged as a warning but does NOT
// prevent the SpoolStore from opening — the store operates without a DLQ in
// that case (fail-open).
func NewSpoolStore(dir string, maxBytes int64, metrics spool.SpoolMetrics, opts ...spool.Option) (*SpoolStore, error) {
	sp, err := spool.NewSpool(dir, maxBytes, metrics, opts...)
	if err != nil {
		return nil, fmt.Errorf("hpc spool store: %w", err)
	}

	ss := &SpoolStore{sp: sp}

	if dlqDir := os.Getenv(envDLQDir); dlqDir != "" {
		dlq, dlqErr := spool.NewDLQ(dlqDir)
		if dlqErr != nil {
			slog.Warn("hpc spool store: DLQ init failed; continuing without DLQ (events may be lost under backpressure)",
				"dlq_dir", dlqDir, "error", dlqErr)
		} else {
			sp.SetDLQ(dlq)
			ss.dlq = dlq
			ss.dlqDir = dlqDir
			slog.Info("hpc spool store: DLQ activated (G-A3)", "dlq_dir", dlqDir)
		}
	}

	slog.Info("hpc spool store: opened", "dir", dir, "max_bytes", maxBytes)
	return ss, nil
}

// Write appends eventJSON to the spool.  It returns spool.ErrBackpressure when
// the spool is full.
func (ss *SpoolStore) Write(eventJSON []byte) error {
	return ss.sp.Write(eventJSON)
}

// commitInterval is how often Drain commits within a pass. A process killed in a
// pass sends again what it sent since the last commit; a commit costs two fsyncs.
const commitInterval = time.Second

// Drain reads up to maxEvents events from the spool, calls fn for each one,
// and commits those fn accepted, about every commitInterval and at the end.  If
// fn returns an error, the events since the last commit stay uncommitted and the
// error is returned. If that error is [spool.ErrStopDrain], the events fn accepted
// are committed and Drain returns nil; the store must be reopened to drain the rest.
//
// An event fn refuses for good (spool.ErrEventRefused) does not stop the ones behind it:
// it is kept beside the spool's segments, reported with a warning, and acknowledged. If it
// cannot be kept, the error is returned and the event stays where it is.
//
// The commits within a pass are what lets a drain that is always killed before the
// pass ends (a job epilog's time limit) get further each time.
//
// Large events are read in several batches, to bound the memory; a pass is still
// maxEvents events.
func (ss *SpoolStore) Drain(maxEvents int, fn func([]byte) error) error {
	lastCommit := time.Now()
	for done := 0; ; {
		batch, err := ss.sp.ReadBatch(maxEvents - done)
		if err != nil && done > 0 {
			return nil // what came before it is sent; the next pass meets the failure again
		}
		if err != nil {
			return fmt.Errorf("hpc spool store: ReadBatch: %w", err)
		}
		accepted := 0
		for _, ev := range batch {
			err := fn(ev)
			if errors.Is(err, spool.ErrStopDrain) {
				return ss.sp.Commit(accepted)
			}
			refused := errors.Is(err, spool.ErrEventRefused)
			if err != nil && !refused {
				return err
			}
			if refused {
				kept, keepErr := ss.sp.SetAsideEvent(ev)
				if keepErr != nil {
					return errors.Join(err, keepErr)
				}
				slog.Warn("spool: the destination refuses this event; it is set aside and was not sent",
					"path", kept, "bytes", len(ev), "error", err)
			}
			accepted++
			if refused || time.Since(lastCommit) >= commitInterval {
				if err := ss.sp.Commit(accepted); err != nil {
					return err
				}
				accepted, lastCommit = 0, time.Now()
			}
		}
		if err := ss.sp.Commit(accepted); err != nil {
			return err
		}
		done += len(batch)
		if done >= maxEvents || !ss.sp.StoppedForSize() {
			return nil
		}
	}
}

// Stats returns a point-in-time snapshot of spool state.
func (ss *SpoolStore) Stats() spool.SpoolStats {
	return ss.sp.Stats()
}

// Close releases spool resources and, if a DLQ is attached, flushes and closes
// it as well.
func (ss *SpoolStore) Close() error {
	spErr := ss.sp.Close()
	if ss.dlq != nil {
		if dlqErr := ss.dlq.Close(); dlqErr != nil && spErr == nil {
			return dlqErr
		}
	}
	return spErr
}

// DLQDir returns the path of the dead-letter queue directory configured via
// NOVA_DLQ_DIR, or an empty string if no DLQ is active.
func (ss *SpoolStore) DLQDir() string {
	return ss.dlqDir
}
