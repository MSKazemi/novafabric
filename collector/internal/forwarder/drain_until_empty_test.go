package forwarder

import (
	"context"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The job-end drain: forward a spool until it is empty, a pass limit is
// reached, or the time limit (the context) is done. A spool that still holds
// events is never deleted by the drain.

func TestForwarder_DrainUntilEmpty_ForwardsEverythingThenReportsDrained(t *testing.T) {
	ss := newStore(t)
	writeEnvelopes(t, ss, "01HJOBEND00000000000000AA", 25)
	pubr := &fakePublisher{}

	forwarded, drained, err := New(ss, pubr, "nova.evidence").DrainUntilEmpty(context.Background(), 10, 100)
	require.NoError(t, err)
	assert.Equal(t, 25, forwarded)
	assert.True(t, drained)
	assert.Len(t, pubr.published, 25)

	// Nothing is left: a second call forwards nothing and is drained.
	again := &fakePublisher{}
	n, drained, err := New(ss, again, "nova.evidence").DrainUntilEmpty(context.Background(), 10, 100)
	require.NoError(t, err)
	assert.Equal(t, 0, n)
	assert.True(t, drained)
	assert.Empty(t, again.published)
}

func TestForwarder_DrainUntilEmpty_PassLimitKeepsTheRest(t *testing.T) {
	ss := newStore(t)
	writeEnvelopes(t, ss, "01HJOBEND00000000000000BB", 25)

	// Two passes of 10 forward 20; the 5 left stay in the spool for a later drain.
	forwarded, drained, err := New(ss, &fakePublisher{}, "nova.evidence").
		DrainUntilEmpty(context.Background(), 10, 2)
	require.NoError(t, err)
	assert.Equal(t, 20, forwarded)
	assert.False(t, drained)

	rest := &fakePublisher{}
	n, drained, err := New(ss, rest, "nova.evidence").DrainUntilEmpty(context.Background(), 10, 100)
	require.NoError(t, err)
	assert.Equal(t, 5, n)
	assert.True(t, drained)
	assert.Len(t, rest.published, 5)
}

func TestForwarder_DrainUntilEmpty_TimeLimitStopsBeforeAnyPass(t *testing.T) {
	ss := newStore(t)
	writeEnvelopes(t, ss, "01HJOBEND00000000000000DD", 3)
	pubr := &fakePublisher{}

	// A done context is the time limit reached: no pass runs, nothing is lost,
	// and the drain is not an error.
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	forwarded, drained, err := New(ss, pubr, "nova.evidence").DrainUntilEmpty(ctx, 10, 100)
	require.NoError(t, err)
	assert.Equal(t, 0, forwarded)
	assert.False(t, drained)
	assert.Empty(t, pubr.published)

	healthy := &fakePublisher{}
	n, _, err := New(ss, healthy, "nova.evidence").DrainUntilEmpty(context.Background(), 10, 100)
	require.NoError(t, err)
	assert.Equal(t, 3, n)
}

func TestForwarder_DrainUntilEmpty_PublishFailureLeavesTheEventInTheSpool(t *testing.T) {
	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "01HJOBEND00000000000000CC", 3)

	forwarded, drained, err := New(ss, &fakePublisher{failAt: 1}, "nova.evidence").
		DrainUntilEmpty(context.Background(), 10, 100)
	require.Error(t, err)
	assert.Equal(t, 0, forwarded)
	assert.False(t, drained)

	// The batch was not committed. The binary exits on this error, and the
	// next process, which reopens the spool, forwards all three. The same open
	// store would not: its in-memory read cursor is already past the batch.
	require.NoError(t, ss.Close())
	ss2 := openStore(t, dir)
	t.Cleanup(func() { _ = ss2.Close() })
	healthy := &fakePublisher{}
	n, drained, err := New(ss2, healthy, "nova.evidence").DrainUntilEmpty(context.Background(), 10, 100)
	require.NoError(t, err)
	assert.Equal(t, 3, n)
	assert.True(t, drained)
	assert.Len(t, healthy.published, 3)
}

func TestForwarder_DrainUntilEmpty_RefusesNonPositiveBounds(t *testing.T) {
	f := New(newStore(t), &fakePublisher{}, "nova.evidence")

	_, _, err := f.DrainUntilEmpty(context.Background(), 0, 10)
	require.ErrorIs(t, err, ErrInvalidOptions)

	_, _, err = f.DrainUntilEmpty(context.Background(), 10, 0)
	require.ErrorIs(t, err, ErrInvalidOptions)
}
