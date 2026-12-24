// Package forwarder is the resident spool-drain that forwards EventEnvelope v1
// records from the local spool to the collector tier (ADR-0092 slice C).
//
// The forwarder is keyless: it publishes UNSIGNED envelopes over NATS to the
// hub, where they are meant to be signed (OQ-C-1 hub-sign default; not
// implemented. Compute nodes hold no NovaSeal keystore, preserving the HPC
// air-gap).
//
// Delivery is at least once. The Drainer commits only events the destination has
// acknowledged, a few at a time within a long batch. If publishing fails
// mid-batch the rest is NOT committed, but the spool's in-memory read
// cursor has already advanced while the persisted checkpoint has not — so the
// uncommitted events are re-read only after a RESTART (a freshly opened spool
// resumes from the first un-acked event). The resident drain loop therefore
// treats a DrainBatch error as fatal and exits, so a new process re-reads the
// in-flight batch (at-least-once on the wire; downstream dedups by event_id).
package forwarder

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// ErrInvalidOptions reports a drain option that can never work: a non-positive
// interval or a non-positive event count per pass. It is returned before
// anything is read from the spool.
var ErrInvalidOptions = errors.New("forwarder: invalid options")

// ValidateOptions checks the drain options [Forwarder.Run] takes, so a caller
// can refuse them as a usage error before opening the spool or connecting to
// NATS. The error wraps [ErrInvalidOptions] and names the option.
func ValidateOptions(interval time.Duration, maxEvents int) error {
	if interval <= 0 {
		return fmt.Errorf("%w: drain interval must be positive, got %s", ErrInvalidOptions, interval)
	}
	if maxEvents <= 0 {
		return fmt.Errorf("%w: max events per pass must be positive, got %d", ErrInvalidOptions, maxEvents)
	}
	return nil
}

// Publisher sends a single event payload to the collector tier under subject.
type Publisher interface {
	Publish(subject string, eventJSON []byte) error
}

// Drainer reads up to maxEvents from the spool, calls fn for each, and commits
// only events whose fn call succeeded, or that it kept elsewhere because fn's error
// wraps spool.ErrEventRefused. If fn returns spool.ErrStopDrain, it commits the
// events before that one and returns nil. *hpc.SpoolStore satisfies this.
type Drainer interface {
	Drain(maxEvents int, fn func([]byte) error) error
}

// Forwarder drains the spool and publishes each event to <prefix>.<run_id>.
type Forwarder struct {
	drainer Drainer
	pub     Publisher
	prefix  string

	// MaxDrainBytes, if positive, ends DrainUntilEmpty before the event that would take
	// what it sent over this many bytes. One event is always sent, however large, so that
	// a spool drained again and again gets empty.
	MaxDrainBytes int64
}

// New returns a Forwarder. prefix is the NATS subject prefix (e.g.
// "nova.evidence"); the per-event subject is "<prefix>.<run_id>".
func New(drainer Drainer, pub Publisher, prefix string) *Forwarder {
	return &Forwarder{drainer: drainer, pub: pub, prefix: prefix}
}

// DrainBatch drains up to maxEvents and publishes each one. The underlying
// Drainer commits the whole batch iff every publish succeeds or is refused for
// good; a refused event is set aside and the ones behind it are still sent.
//
// maxEvents must be positive: the spool reads nothing for zero or less, so such
// a pass would "succeed" while forwarding nothing, forever.
func (f *Forwarder) DrainBatch(maxEvents int) error {
	_, _, err := f.drainPass(maxEvents, func([]byte) error { return nil })
	return err
}

// drainPass is DrainBatch that also reports how many events the committed
// batch held (read) and how many of them were published (forwarded); the others were set
// aside. Both are 0 for a failed one, although the Drainer may have committed its start.
// admit is asked before each event is published.
func (f *Forwarder) drainPass(maxEvents int, admit func([]byte) error) (read, forwarded int, err error) {
	if maxEvents <= 0 {
		return 0, 0, fmt.Errorf("%w: max events per pass must be positive, got %d", ErrInvalidOptions, maxEvents)
	}
	err = f.drainer.Drain(maxEvents, func(ev []byte) error {
		if err := admit(ev); err != nil {
			return err
		}
		read++
		if err := f.pub.Publish(f.subjectFor(ev), ev); err != nil {
			return fmt.Errorf("forwarder: publish: %w", err)
		}
		forwarded++
		return nil
	})
	if err != nil {
		return 0, 0, err
	}
	return read, forwarded, nil
}

// DrainUntilEmpty is the job-end drain. It drains the spool in passes of
// at most maxEvents, for at most maxPasses passes, and stops early when a pass
// finds nothing to read, at MaxDrainBytes, or when ctx is done (the time limit). It returns how
// many events were forwarded and committed, and whether the spool was found
// empty (drained). An unfinished drain is not an error: the events it did not
// forward stay in the spool for a later drain.
//
// The spool is never deleted here. A publish failure is returned at once and
// leaves the failed event and those after it uncommitted, as in DrainBatch: the caller
// must not drain the same open spool again, only a reopened one. ctx is checked
// between passes only: a pass already running finishes, so a publisher's own
// timeout bounds it.
//
// maxEvents and maxPasses must be positive: a non-positive pass limit would
// forward nothing and look like success.
func (f *Forwarder) DrainUntilEmpty(ctx context.Context, maxEvents, maxPasses int) (forwarded int, drained bool, err error) {
	if maxPasses <= 0 {
		return 0, false, fmt.Errorf("%w: max passes must be positive, got %d", ErrInvalidOptions, maxPasses)
	}
	admitted, full := int64(0), false // bytes of events, those the destination refused included
	admit := func(ev []byte) error {
		if f.MaxDrainBytes > 0 && admitted > 0 && admitted+int64(len(ev)) > f.MaxDrainBytes {
			full = true
			return spool.ErrStopDrain
		}
		admitted += int64(len(ev))
		return nil
	}
	for pass := 0; pass < maxPasses; pass++ {
		if ctx.Err() != nil {
			return forwarded, false, nil
		}
		read, sent, err := f.drainPass(maxEvents, admit)
		if err != nil {
			return forwarded, false, err
		}
		forwarded += sent
		if full {
			return forwarded, false, nil
		}
		if read == 0 {
			return forwarded, true, nil
		}
	}
	return forwarded, false, nil
}

// Run is the resident drain loop: it drains the spool every interval until ctx
// is cancelled (graceful shutdown → nil). A DrainBatch error is fatal and is
// returned immediately: the spool's in-memory cursor has advanced past the
// uncommitted batch, so only a fresh process (restart) re-reads it. The caller
// (the binary) is expected to exit non-zero and be restarted by its supervisor.
//
// A non-positive interval or maxEvents is refused with [ErrInvalidOptions]
// before the first pass: time.NewTicker panics on a non-positive interval (after
// a pass had already run), and a non-positive maxEvents forwarded nothing while
// looking healthy.
func (f *Forwarder) Run(ctx context.Context, interval time.Duration, maxEvents int) error {
	if err := ValidateOptions(interval, maxEvents); err != nil {
		return err
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		if err := f.DrainBatch(maxEvents); err != nil {
			return err
		}
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
		}
	}
}

// subjectFor derives the publish subject from the envelope's run_id. Events
// without a parseable run_id go to "<prefix>.unknown" rather than being dropped.
//
// So do events whose run_id is not a single NATS subject token. A run_id with
// whitespace made every publish fail (nats.go refuses the subject), and since a
// publish failure is fatal and the restarted process re-reads the same event,
// one such event stopped the spool from ever forwarding again. A '.', '*' or
// '>' would split the run across subjects or turn it into a wildcard.
func (f *Forwarder) subjectFor(eventJSON []byte) string {
	// A map, not a struct: encoding/json matches a struct's field names without regard
	// to case, so "RUN_ID" beside (or instead of) "run_id" chose the subject. Every other
	// reader of the envelope takes the exact name only.
	var env map[string]json.RawMessage
	var runID string
	if json.Unmarshal(eventJSON, &env) != nil || json.Unmarshal(env["run_id"], &runID) != nil ||
		!isSubjectToken(runID) {
		return f.prefix + ".unknown"
	}
	return f.prefix + "." + runID
}

// maxRunIDToken bounds the run_id used as a subject token. The envelope's
// run_id is a 26-character ULID; nats-server closes the connection when a
// protocol line exceeds max_control_line (4096 bytes by default), and nats.go
// does not check the length first, so an over-long run_id wedged the spool
// exactly as a space did.
const maxRunIDToken = 256

// isSubjectToken reports whether s can stand as one token of a NATS subject:
// non-empty, at most maxRunIDToken bytes, with no token separator ('.'), no
// wildcard ('*', '>'), and no space or control character.
func isSubjectToken(s string) bool {
	if s == "" || len(s) > maxRunIDToken {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if c <= ' ' || c == 0x7f || c == '.' || c == '*' || c == '>' {
			return false
		}
	}
	return true
}
