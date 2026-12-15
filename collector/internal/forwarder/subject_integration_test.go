//go:build integration

package forwarder

import (
	"encoding/json"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// Each run_id is drained against a real JetStream server.
func TestNATSPublisher_AnOddRunIDDoesNotStopTheDrain(t *testing.T) {
	pub, err := NewNATSPublisher(NATSConfig{URL: startJetStream(t), Stream: "C0SUBJ", SubjectPrefix: "c0subj.evidence", CreateStream: true})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	for _, runID := range []string{"my run", "a\tb", "a\nb", ".a", "a.", "a..b"} {
		ss := openStore(t, t.TempDir())
		ev, err := json.Marshal(map[string]string{"run_id": runID})
		require.NoError(t, err)
		require.NoError(t, ss.Write(ev))
		assert.NoError(t, New(ss, pub, "c0subj.evidence").DrainBatch(10), "run_id %q", runID)
		require.NoError(t, ss.Close())
	}
}
