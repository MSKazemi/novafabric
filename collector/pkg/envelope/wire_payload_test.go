package envelope_test

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The schema and the Python writer make payload a JSON object. Go read it into a
// []byte, which encoding/json maps to a base64 string: every envelope with a
// payload failed to decode, and one written by Go did not match the schema.
func TestEventEnvelope_ReadsAndWritesTheCorpusPayloads(t *testing.T) {
	files, err := filepath.Glob("../../../schemas/event-envelope-v1/corpus/[0-9]*.json")
	require.NoError(t, err)
	require.NotEmpty(t, files)
	withPayload := 0
	for _, path := range files {
		raw, err := os.ReadFile(path)
		require.NoError(t, err)
		var want struct {
			Payload json.RawMessage `json:"payload"`
		}
		require.NoError(t, json.Unmarshal(raw, &want))

		var e envelope.EventEnvelope
		require.NoError(t, json.Unmarshal(raw, &e), path)
		out, err := json.Marshal(&e)
		require.NoError(t, err)
		var got map[string]json.RawMessage
		require.NoError(t, json.Unmarshal(out, &got))
		if len(want.Payload) == 0 || string(want.Payload) == "null" {
			assert.NotContains(t, got, "payload", path)
			continue
		}
		withPayload++
		assert.JSONEq(t, string(want.Payload), string(got["payload"]), path)
	}
	assert.NotZero(t, withPayload)
}

// A null payload means "no payload", as in Python: no CloudEvent data.
func TestEventEnvelope_NullPayloadIsAbsent(t *testing.T) {
	e := envelope.New("RunStarted", "agent", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FAV")
	require.NoError(t, json.Unmarshal([]byte(`{"payload": null}`), e))
	assert.Empty(t, e.Payload)
	ce, err := envelope.ToCloudEvent(e)
	require.NoError(t, err)
	assert.Empty(t, ce.Data())
}
