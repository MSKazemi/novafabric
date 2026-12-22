package forwarder

import (
	"context"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// countingDrainer records how often the forwarder asked the spool for events.
type countingDrainer struct {
	calls int
}

func (d *countingDrainer) Drain(_ int, _ func([]byte) error) error {
	d.calls++
	return nil
}

// A zero interval used to panic in time.NewTicker after the first pass; a
// negative one too. Both are now refused before anything is read.
func TestForwarder_Run_RefusesNonPositiveInterval(t *testing.T) {
	for _, interval := range []time.Duration{0, -time.Second} {
		d := &countingDrainer{}
		var err error
		require.NotPanics(t, func() {
			err = New(d, &fakePublisher{}, "nova.evidence").Run(context.Background(), interval, 10)
		}, "interval %s", interval)
		require.ErrorIs(t, err, ErrInvalidOptions, "interval %s", interval)
		assert.Contains(t, err.Error(), "drain interval must be positive")
		assert.Zero(t, d.calls, "nothing may be drained with interval %s", interval)
	}
}

// --max-events 0 used to run forever and forward nothing: the spool reads zero
// events for a zero limit, so every pass "succeeded".
func TestForwarder_Run_RefusesNonPositiveMaxEvents(t *testing.T) {
	for _, maxEvents := range []int{0, -1} {
		d := &countingDrainer{}
		err := New(d, &fakePublisher{}, "nova.evidence").Run(context.Background(), time.Millisecond, maxEvents)
		require.ErrorIs(t, err, ErrInvalidOptions, "maxEvents %d", maxEvents)
		assert.Contains(t, err.Error(), "max events per pass must be positive")
		assert.Zero(t, d.calls, "nothing may be drained with maxEvents %d", maxEvents)
	}
}

func TestForwarder_DrainBatch_RefusesNonPositiveMaxEvents(t *testing.T) {
	d := &countingDrainer{}
	err := New(d, &fakePublisher{}, "nova.evidence").DrainBatch(0)
	require.ErrorIs(t, err, ErrInvalidOptions)
	assert.Zero(t, d.calls)
}

// cancelAfter cancels the run once it has published n events, so a test waits for
// the work itself, not for a fixed time that a loaded machine can overrun.
type cancelAfter struct {
	fakePublisher
	n      int
	cancel context.CancelFunc
}

func (c *cancelAfter) Publish(subject string, eventJSON []byte) error {
	err := c.fakePublisher.Publish(subject, eventJSON)
	if len(c.published) >= c.n {
		c.cancel()
	}
	return err
}

// The smallest valid values still drain and stop cleanly on cancel.
func TestForwarder_Run_AcceptsSmallestValidOptions(t *testing.T) {
	ss := newStore(t)
	writeEnvelopes(t, ss, "01HRESIDENT0000000000000EE", 2)

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second) // safety net only
	defer cancel()
	pubr := &cancelAfter{n: 2, cancel: cancel}
	require.NoError(t, New(ss, pubr, "nova.evidence").Run(ctx, time.Nanosecond, 1))
	assert.Len(t, pubr.published, 2) // one event per pass, both forwarded
	assert.NotErrorIs(t, ctx.Err(), context.DeadlineExceeded, "stopped by the safety timeout, not by the work")
}
