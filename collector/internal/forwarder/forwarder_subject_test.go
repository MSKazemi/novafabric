package forwarder

import (
	"encoding/json"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestSubjectFor_ValidRunIDIsUsedVerbatim(t *testing.T) {
	f := New(nil, nil, "nova.evidence")
	assert.Equal(t, "nova.evidence.01HRESIDENT0000000000000FF",
		f.subjectFor([]byte(`{"run_id":"01HRESIDENT0000000000000FF"}`)))
	// Hyphens, underscores and non-ASCII letters are legal in a NATS token.
	assert.Equal(t, "nova.evidence.run-1_a", f.subjectFor([]byte(`{"run_id":"run-1_a"}`)))
	assert.Equal(t, "nova.evidence.läuf", f.subjectFor([]byte(`{"run_id":"läuf"}`)))
}

func TestSubjectFor_RunIDThatIsNotOneTokenGoesToUnknown(t *testing.T) {
	f := New(nil, nil, "nova.evidence")
	for _, runID := range []string{
		"",           // empty (already handled before the fix)
		"a b",        // space: nats.go rejects the subject
		"a\tb",       // tab
		"a\r\nPUB x", // CR/LF
		"a.b",        // would split into two tokens
		"a.",         // empty trailing token
		"*",          // wildcard
		">",          // full wildcard
		"a\x7fb",     // DEL
		"a\x00b",     // NUL
	} {
		ev, err := jsonEvent(runID)
		require.NoError(t, err)
		assert.Equal(t, "nova.evidence.unknown", f.subjectFor(ev), "run_id %q", runID)
	}
}

func TestSubjectFor_UnparseableEventStillGoesToUnknown(t *testing.T) {
	f := New(nil, nil, "nova.evidence")
	assert.Equal(t, "nova.evidence.unknown", f.subjectFor([]byte(`not json`)))
	assert.Equal(t, "nova.evidence.unknown", f.subjectFor([]byte(`{"run_id":42}`)))
}

// One event with a bad run_id used to make every drain pass fail: the batch was
// never committed, the restarted forwarder re-read the same event, and nothing
// behind it was ever forwarded.
func TestForwarder_DrainBatch_BadRunIDDoesNotWedgeTheSpool(t *testing.T) {
	ss := newStore(t)
	require.NoError(t, ss.Write([]byte(`{"run_id":"has space","seq":0}`)))
	writeEnvelopes(t, ss, "01HRESIDENT0000000000000GG", 2)
	pubr := &fakePublisher{}

	require.NoError(t, New(ss, pubr, "nova.evidence").DrainBatch(10))
	require.Len(t, pubr.published, 3)
	assert.Equal(t, "nova.evidence.unknown", pubr.published[0].subject)
	assert.Equal(t, "nova.evidence.01HRESIDENT0000000000000GG", pubr.published[1].subject)

	// The batch was committed: nothing is left to drain.
	again := &fakePublisher{}
	require.NoError(t, New(ss, again, "nova.evidence").DrainBatch(10))
	assert.Empty(t, again.published)
}

// jsonEvent builds a valid JSON envelope, so a test case reaches the run_id
// check instead of failing to parse (Go's %q escapes are not JSON).
func jsonEvent(runID string) ([]byte, error) {
	return json.Marshal(map[string]string{"run_id": runID})
}
