package envelope_test

import (
	"encoding/json"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
	cloudevents "github.com/cloudevents/sdk-go/v2"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The Python mapping is tested against the same file
// (tests/test_envelope_cloudevents.py). A null source is an id both refuse.
func TestToCloudEvent_SourceMatchesThePythonMapping(t *testing.T) {
	raw, err := os.ReadFile("testdata/agent_id_sources.json")
	require.NoError(t, err)
	var cases []struct {
		AgentID string  `json:"agent_id"`
		Source  *string `json:"source"`
	}
	require.NoError(t, json.Unmarshal(raw, &cases))
	require.NotEmpty(t, cases)
	for _, c := range cases {
		t.Run(url.QueryEscape(c.AgentID), func(t *testing.T) {
			e := validEnvelope(c.AgentID)
			ce, err := envelope.ToCloudEvent(e)
			if c.Source == nil {
				require.ErrorIs(t, err, envelope.ErrInvalidAgentID)
				return
			}
			require.NoError(t, err)
			require.NoError(t, ce.Validate())
			assert.Equal(t, *c.Source, ce.Source())
			back, err := envelope.FromCloudEvent(ce)
			require.NoError(t, err)
			assert.Equal(t, c.AgentID, back.AgentID)

			// Over the wire the SDK parses the source as a URL.
			wire, err := json.Marshal(ce)
			require.NoError(t, err)
			var fields map[string]any
			require.NoError(t, json.Unmarshal(wire, &fields))
			assert.Equal(t, *c.Source, fields["source"])
			var received cloudevents.Event
			err = json.Unmarshal(wire, &received)
			if _, parseErr := url.Parse(*c.Source); parseErr != nil {
				require.Error(t, err, "an id the SDK cannot read is an error, not another id")
				return
			}
			require.NoError(t, err)
			back, err = envelope.FromCloudEvent(received)
			require.NoError(t, err)
			want := c.AgentID
			if strings.HasSuffix(want, "#") { // net/url does not record an empty fragment
				want = strings.TrimSuffix(want, "#")
			}
			assert.Equal(t, want, back.AgentID)
		})
	}
}

func TestToCloudEvent_SourceOfTheCorpus(t *testing.T) {
	files, err := filepath.Glob("../../../schemas/event-envelope-v1/corpus/[0-9]*.json")
	require.NoError(t, err)
	require.NotEmpty(t, files)
	for _, path := range files {
		raw, err := os.ReadFile(path)
		require.NoError(t, err)
		var e envelope.EventEnvelope
		require.NoError(t, json.Unmarshal(raw, &e))
		ce, err := envelope.ToCloudEvent(&e)
		require.NoError(t, err, path)
		assert.Equal(t, "nova://agent/"+e.AgentID, ce.Source(), path)
	}
}

// A Go string can hold bytes that no JSON envelope can.
func TestToCloudEvent_RefusesAnAgentIDThatIsNotUTF8(t *testing.T) {
	_, err := envelope.ToCloudEvent(validEnvelope("caf\xe9"))
	require.ErrorIs(t, err, envelope.ErrInvalidAgentID)
}

func TestFromCloudEvent_RefusesAnAgentIDTheSchemaDoesNotAllow(t *testing.T) {
	ce := validEvent()
	ce.SetSource("nova://agent/a b")
	_, err := envelope.FromCloudEvent(ce)
	require.ErrorIs(t, err, envelope.ErrInvalidAgentID)
}

func validEnvelope(agentID string) *envelope.EventEnvelope {
	return envelope.New("RunStarted", agentID, "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FAV")
}
