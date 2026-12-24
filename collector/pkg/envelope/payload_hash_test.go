package envelope_test

import (
	"encoding/json"
	"os"
	"testing"
	"time"

	cloudevents "github.com/cloudevents/sdk-go/v2"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
)

// payloadHashCase is one payload as an envelope arrives with it and as Go writes it
// again. The Python test (tests/envelope/test_payload_hash_contract.py) reads the same
// file and checks that payload_hash fits both texts.
type payloadHashCase struct {
	Name        string `json:"name"`
	Received    string `json:"received"`
	Sent        string `json:"sent"`
	PayloadHash string `json:"payload_hash"`
}

func payloadHashCases(t *testing.T) []payloadHashCase {
	t.Helper()
	raw, err := os.ReadFile("testdata/payload_hash_cases.json")
	require.NoError(t, err)
	var cases []payloadHashCase
	require.NoError(t, json.Unmarshal(raw, &cases))
	require.NotEmpty(t, cases)
	return cases
}

func decodeCase(t *testing.T, c payloadHashCase) *envelope.EventEnvelope {
	t.Helper()
	e := envelope.New("RunStarted", "agent", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FAV")
	e.StartedAt = time.Date(2026, 12, 24, 0, 0, 0, 0, time.UTC)
	wire := `{"payload":` + c.Received + `,"payload_hash":"` + c.PayloadHash + `"}`
	require.NoError(t, json.Unmarshal([]byte(wire), e))
	require.Equal(t, c.Received, string(e.Payload), "decoding keeps the received bytes")
	return e
}

// Go writes a payload with other bytes than it read (no whitespace, <, >, &, U+2028 and
// U+2029 escaped) but with the same value, so a hash of the value still fits. A number
// that lost digits, or a reordered or dropped key, would show here.
func TestPayloadHash_GoWritesTheTextTheFixtureNames(t *testing.T) {
	for _, c := range payloadHashCases(t) {
		t.Run(c.Name, func(t *testing.T) {
			out, err := json.Marshal(decodeCase(t, c))
			require.NoError(t, err)
			var got struct {
				Payload     json.RawMessage `json:"payload"`
				PayloadHash string          `json:"payload_hash"`
			}
			require.NoError(t, json.Unmarshal(out, &got))
			assert.Equal(t, c.Sent, string(got.Payload))
			assert.Equal(t, c.PayloadHash, got.PayloadHash)
		})
	}
}

// The OTLP body and the CloudEvents data carry the payload as bytes, unchanged.
func TestPayloadHash_MappingsKeepThePayloadBytes(t *testing.T) {
	for _, c := range payloadHashCases(t) {
		t.Run(c.Name, func(t *testing.T) {
			e := decodeCase(t, c)

			fromOTLP, err := envelope.FromOTLPLogRecord(envelope.ToOTLPLogRecord(e))
			require.NoError(t, err)
			assert.Equal(t, c.Received, string(fromOTLP.Payload))
			assert.Equal(t, c.PayloadHash, fromOTLP.PayloadHash)

			ce, err := envelope.ToCloudEvent(e)
			require.NoError(t, err)
			wire, err := json.Marshal(ce)
			require.NoError(t, err)
			assert.Equal(t, c.Received, string(payloadOfCloudEvent(t, wire).Payload))

			// Python writes the payload as "data", not as "data_base64".
			python := `{"specversion":"1.0","id":"e","source":"nova://agent/a","type":"RunStarted",` +
				`"time":"2026-12-24T00:00:00Z","datacontenttype":"application/json",` +
				`"novarunglobal":"g","novarun":"r","novapayloadhash":"` + c.PayloadHash + `",` +
				`"data":` + c.Received + `}`
			read := payloadOfCloudEvent(t, []byte(python))
			assert.Equal(t, c.Received, string(read.Payload))
			assert.Equal(t, c.PayloadHash, read.PayloadHash)
		})
	}
}

func payloadOfCloudEvent(t *testing.T, wire []byte) *envelope.EventEnvelope {
	t.Helper()
	var ce cloudevents.Event
	require.NoError(t, json.Unmarshal(wire, &ce))
	e, err := envelope.FromCloudEvent(ce)
	require.NoError(t, err)
	return e
}
