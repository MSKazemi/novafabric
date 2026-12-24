package forwarder

import (
	"context"
	"fmt"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestMaxDrainBytesEndsTheDrainAndKeepsTheRest(t *testing.T) {
	dir := t.TempDir()
	ss := openStore(t, dir)
	for i := range 10 {
		require.NoError(t, ss.Write(fmt.Appendf(nil, `{"n":%d,"x":"%s"}`, i, strings.Repeat("x", 86))))
	}
	var got []string
	for drained, round := false, 0; !drained; round++ {
		require.Less(t, round, 5, "each drain gets further")
		pubr := &fakePublisher{}
		f := New(openStore(t, dir), pubr, "nova.evidence")
		f.MaxDrainBytes = 350 // three events of 100 bytes
		n, empty, err := f.DrainUntilEmpty(context.Background(), 4, 100)
		require.NoError(t, err)
		assert.Equal(t, n, len(pubr.published))
		assert.LessOrEqual(t, n, 3)
		for _, p := range pubr.published {
			got = append(got, string(p.event[:6]))
		}
		drained = empty
	}
	assert.Equal(t, `{"n":0 {"n":1 {"n":2 {"n":3 {"n":4 {"n":5 {"n":6 {"n":7 {"n":8 {"n":9`,
		strings.Join(got, " "), "each event once: those sent before the limit are committed")
}

func TestAnEventOverMaxDrainBytesIsStillSent(t *testing.T) {
	dir := t.TempDir()
	writeEnvelopes(t, openStore(t, dir), "01HJOBEND00000000000000EE", 2)
	for _, wantEmpty := range []bool{false, true} {
		f := New(openStore(t, dir), &fakePublisher{}, "nova.evidence")
		f.MaxDrainBytes = 1
		n, empty, err := f.DrainUntilEmpty(context.Background(), 10, 100)
		require.NoError(t, err)
		assert.Equal(t, 1, n)
		assert.Equal(t, wantEmpty, empty)
	}
}

// Large events are read from the spool in several batches; a pass is still maxEvents events.
func TestAPassOfLargeEventsIsStillWhole(t *testing.T) {
	ss := newStore(t)
	for range 20 {
		require.NoError(t, ss.Write([]byte(`{"x":"`+strings.Repeat("x", 1000<<10)+`"}`)))
	}
	pubr := &fakePublisher{}
	require.NoError(t, New(ss, pubr, "nova.evidence").DrainBatch(19))
	assert.Len(t, pubr.published, 19)
}
