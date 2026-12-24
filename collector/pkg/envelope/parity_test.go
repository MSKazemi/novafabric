package envelope_test

import (
	"bytes"
	"encoding/json"
	"os"
	"strconv"
	"strings"
	"testing"

	cloudevents "github.com/cloudevents/sdk-go/v2"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
)

const parityRun = "01ARZ3NDEKTSV4RRFFQ69G5FAV"

// parityCases is what both languages must do with the same input. The Python test
// (tests/envelope/test_go_python_parity.py) reads the same file.
type parityCases struct {
	CloudEventAttributes []struct {
		Name       string                 `json:"name"`
		Attributes map[string]interface{} `json:"attributes"`
		Kept       map[string]interface{} `json:"kept"`
	} `json:"cloudevent_attributes"`
	StashCannotSet struct {
		Extensions json.RawMessage        `json:"cloudevents_extensions"`
		Written    map[string]interface{} `json:"written"`
	} `json:"stash_cannot_set"`
	UnknownFields []struct {
		Name   string `json:"name"`
		Fields string `json:"fields"`
	} `json:"unknown_fields"`
	StartedAt []struct {
		Text     string `json:"text"`
		UnixNano string `json:"unix_nano"`
	} `json:"started_at"`
	StartedAtRefused []string `json:"started_at_refused"`
}

func readParityCases(t *testing.T) parityCases {
	t.Helper()
	raw, err := os.ReadFile("testdata/envelope_parity_cases.json")
	require.NoError(t, err)
	var cases parityCases
	decodeNumbers(t, raw, &cases)
	require.NotEmpty(t, cases.CloudEventAttributes)
	require.NotEmpty(t, cases.StashCannotSet.Written)
	require.NotEmpty(t, cases.UnknownFields)
	require.NotEmpty(t, cases.StartedAt)
	require.NotEmpty(t, cases.StartedAtRefused)
	return cases
}

// decodeNumbers decodes without turning numbers into float64, which hides lost digits.
func decodeNumbers(t *testing.T, raw []byte, out interface{}) {
	t.Helper()
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	require.NoError(t, dec.Decode(out), string(raw))
}

// wireEvent is a CloudEvent as Python writes it, with attributes added.
func wireEvent(t *testing.T, attributes map[string]interface{}) cloudevents.Event {
	t.Helper()
	wire := map[string]interface{}{
		"specversion": "1.0", "id": parityRun, "source": "nova://agent/a", "type": "RunStarted",
		"time": "2026-12-24T05:00:00Z", "datacontenttype": "application/json",
		"traceparent":   "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
		"novarunglobal": parityRun, "novarun": parityRun, "data": map[string]interface{}{"k": 1},
	}
	for name, value := range attributes {
		wire[name] = value
	}
	raw, err := json.Marshal(wire)
	require.NoError(t, err)
	var ce cloudevents.Event
	require.NoError(t, json.Unmarshal(raw, &ce), string(raw))
	return ce
}

// throughJSON is the envelope after a service wrote it and another one read it.
func throughJSON(t *testing.T, e *envelope.EventEnvelope) *envelope.EventEnvelope {
	t.Helper()
	raw, err := json.Marshal(e)
	require.NoError(t, err)
	var out envelope.EventEnvelope
	require.NoError(t, json.Unmarshal(raw, &out))
	return &out
}

func written(t *testing.T, e *envelope.EventEnvelope) map[string]interface{} {
	t.Helper()
	ce, err := envelope.ToCloudEvent(e)
	require.NoError(t, err)
	raw, err := json.Marshal(ce)
	require.NoError(t, err)
	var out map[string]interface{}
	decodeNumbers(t, raw, &out)
	return out
}

// A CloudEvents intermediary should forward the attributes it does not know. Only
// subject, dataschema and datacontenttype used to survive.
func TestParity_CloudEventAttributesSurvive(t *testing.T) {
	for _, c := range readParityCases(t).CloudEventAttributes {
		t.Run(c.Name, func(t *testing.T) {
			e, err := envelope.FromCloudEvent(wireEvent(t, c.Attributes))
			require.NoError(t, err)
			raw, err := json.Marshal(e)
			require.NoError(t, err)
			var wire map[string]interface{}
			decodeNumbers(t, raw, &wire)
			assert.Equal(t, c.Kept, wire["cloudevents_extensions"])

			for _, sender := range []*envelope.EventEnvelope{e, throughJSON(t, e)} {
				out := written(t, sender)
				for name := range c.Attributes {
					want, kept := c.Kept[name]
					if !kept {
						assert.NotContains(t, out, name)
						continue
					}
					assert.Equal(t, want, out[name], name)
				}
			}
		})
	}
}

// The stash is for attributes the envelope has no field for. A null tenant_id must not
// become the tenant the stash names.
func TestParity_TheStashSetsNoAttributeOfTheEnvelope(t *testing.T) {
	c := readParityCases(t).StashCannotSet
	e, err := envelope.FromCloudEvent(wireEvent(t, map[string]interface{}{"data": nil}))
	require.NoError(t, err)
	want := written(t, e)
	for name, value := range c.Written {
		want[name] = value
	}

	require.NoError(t, json.Unmarshal([]byte(`{"cloudevents_extensions":`+string(c.Extensions)+`}`), e))

	assert.Equal(t, want, written(t, e))
}

// CloudEvents has no type for these. Dropping or truncating one would forward another
// event than the one received.
func TestToCloudEvent_RefusesAnAttributeCloudEventsCannotCarry(t *testing.T) {
	for _, c := range []struct{ name, stash string }{
		{"integer beyond 32 bits", `{"counter":9007199254740993}`},
		{"fraction", `{"ratio":1.5}`},
		{"object", `{"nested":{"a":1}}`},
		{"name", `{"not-a-name":"x"}`},
	} {
		t.Run(c.name, func(t *testing.T) {
			e, err := envelope.FromCloudEvent(wireEvent(t, nil))
			require.NoError(t, err)
			require.NoError(t, json.Unmarshal([]byte(`{"cloudevents_extensions":`+c.stash+`}`), e))

			_, err = envelope.ToCloudEvent(e)

			assert.ErrorIs(t, err, envelope.ErrInvalidExtension)
		})
	}
	e, err := envelope.FromCloudEvent(wireEvent(t, nil))
	require.NoError(t, err)
	e.CloudEventsExtensions = map[string]interface{}{"ratio": 1.5}
	_, err = envelope.ToCloudEvent(e)
	assert.ErrorIs(t, err, envelope.ErrInvalidExtension, "set by a Go caller")
}

// envelopeText is an envelope with fields added, as it arrives.
func envelopeText(startedAt, fields string) string {
	text := `{"envelope_version":"1","schema_version":"event-envelope/1","event_id":"` + parityRun +
		`","global_run_id":"` + parityRun + `","run_id":"` + parityRun + `","parent_run_id":null,` +
		`"event_type":"RunStarted","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736",` +
		`"span_id":"00f067aa0ba902b7","agent_id":"a","cluster_id":null,"tenant_id":null,` +
		`"started_at":"` + startedAt + `","payload":{"k":1}`
	if fields != "" {
		text += "," + fields[1:len(fields)-1]
	}
	return text + "}"
}

// The schema allows fields it does not name, and Python writes them again. Go dropped them,
// and read "Run_ID" as run_id because encoding/json ignores the case of a name.
func TestParity_UnknownEnvelopeFieldsSurvive(t *testing.T) {
	for _, c := range readParityCases(t).UnknownFields {
		t.Run(c.Name, func(t *testing.T) {
			received := envelopeText("2026-12-24T05:00:00Z", c.Fields)
			var want, got map[string]interface{}
			decodeNumbers(t, []byte(received), &want)
			var e envelope.EventEnvelope
			require.NoError(t, json.Unmarshal([]byte(received), &e))

			raw, err := json.Marshal(throughJSON(t, &e))

			require.NoError(t, err)
			decodeNumbers(t, raw, &got)
			assert.Equal(t, want, got)
			assert.Equal(t, parityRun, e.RunID)
			assert.Nil(t, e.TenantID)
		})
	}
}

// A field the envelope defines is written from its Go field only.
func TestEventEnvelope_UnknownFieldsCannotOverrideAField(t *testing.T) {
	var e envelope.EventEnvelope
	require.NoError(t, json.Unmarshal([]byte(envelopeText("2026-12-24T05:00:00Z", "")), &e))
	assert.Nil(t, e.UnknownFields)
	e.UnknownFields = map[string]json.RawMessage{
		"run_id": json.RawMessage(`"other"`), "payload_hash": json.RawMessage(`"other"`),
	}

	raw, err := json.Marshal(&e)

	require.NoError(t, err)
	assert.Equal(t, 1, bytes.Count(raw, []byte(`"run_id"`)))
	assert.NotContains(t, string(raw), "other")
}

// The written text may differ (UTC, no trailing zeros); the instant may not.
func TestParity_StartedAtKeepsTheInstant(t *testing.T) {
	for _, c := range readParityCases(t).StartedAt {
		t.Run(c.Text, func(t *testing.T) {
			want, err := strconv.ParseInt(c.UnixNano, 10, 64)
			require.NoError(t, err)
			var e envelope.EventEnvelope
			require.NoError(t, json.Unmarshal([]byte(envelopeText(c.Text, "")), &e))

			fromOTLP, err := envelope.FromOTLPLogRecord(envelope.ToOTLPLogRecord(&e))
			require.NoError(t, err)
			ce, err := envelope.ToCloudEvent(&e)
			require.NoError(t, err)
			raw, err := json.Marshal(ce)
			require.NoError(t, err)
			var read cloudevents.Event
			require.NoError(t, json.Unmarshal(raw, &read))
			fromCloudEvent, err := envelope.FromCloudEvent(read)
			require.NoError(t, err)

			for _, got := range []*envelope.EventEnvelope{&e, throughJSON(t, &e), fromOTLP, fromCloudEvent} {
				assert.Equal(t, want, got.StartedAt.UnixNano())
			}
		})
	}
}

// Python accepted any text as started_at. Neither language reads these as a time.
func TestParity_ATextThatIsNoTimeIsRefused(t *testing.T) {
	for _, text := range readParityCases(t).StartedAtRefused {
		quoted, err := json.Marshal(text)
		require.NoError(t, err)
		received := strings.Replace(envelopeText("X", ""), `"X"`, string(quoted), 1)
		var e envelope.EventEnvelope
		assert.Error(t, json.Unmarshal([]byte(received), &e), text)
	}
}
