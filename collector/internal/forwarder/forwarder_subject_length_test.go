package forwarder

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// A run_id with no space or wildcard can still be too long for one NATS
// protocol line: nats-server closes the connection past max_control_line
// (4096 bytes), nats.go does not check first, and the spool wedged.
func TestSubjectFor_OverLongRunIDGoesToUnknown(t *testing.T) {
	f := New(nil, nil, "nova.evidence")
	for _, n := range []int{maxRunIDToken + 1, 4096, 1 << 16} {
		ev, err := jsonEvent(strings.Repeat("A", n))
		require.NoError(t, err)
		assert.Equal(t, "nova.evidence.unknown", f.subjectFor(ev), "run_id of %d bytes", n)
	}
}

func TestSubjectFor_RunIDAtTheLimitIsKept(t *testing.T) {
	f := New(nil, nil, "nova.evidence")
	runID := strings.Repeat("A", maxRunIDToken)
	ev, err := jsonEvent(runID)
	require.NoError(t, err)
	assert.Equal(t, "nova.evidence."+runID, f.subjectFor(ev))
}

func TestSubjectFor_ULIDIsWellUnderTheLimit(t *testing.T) {
	assert.Less(t, len("01HRESIDENT0000000000000FF"), maxRunIDToken)
}

// The limit counts bytes: multi-byte UTF-8 reaches it in fewer characters.
func TestSubjectFor_LimitCountsBytesNotRunes(t *testing.T) {
	f := New(nil, nil, "nova.evidence")
	runID := strings.Repeat("ä", maxRunIDToken/2+1) // 2 bytes each
	ev, err := jsonEvent(runID)
	require.NoError(t, err)
	assert.Equal(t, "nova.evidence.unknown", f.subjectFor(ev))
}

func TestForwarder_DrainBatch_OverLongRunIDDoesNotWedgeTheSpool(t *testing.T) {
	ss := newStore(t)
	ev, err := jsonEvent(strings.Repeat("Z", 5000))
	require.NoError(t, err)
	require.NoError(t, ss.Write(ev))
	writeEnvelopes(t, ss, "01HRESIDENT0000000000000HH", 1)
	pubr := &fakePublisher{}

	require.NoError(t, New(ss, pubr, "nova.evidence").DrainBatch(10))
	require.Len(t, pubr.published, 2)
	assert.Equal(t, "nova.evidence.unknown", pubr.published[0].subject)
	assert.Equal(t, "nova.evidence.01HRESIDENT0000000000000HH", pubr.published[1].subject)
}
