package envelope_test

import (
	"encoding/json"
	"testing"
	"time"

	cloudevents "github.com/cloudevents/sdk-go/v2"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
)

// validEvent returns a CloudEvent carrying every attribute FromCloudEvent requires.
func validEvent() cloudevents.Event {
	ce := cloudevents.NewEvent()
	ce.SetID("01JVXK00000000000000000000")
	ce.SetSource("nova://agent/agent-1")
	ce.SetType("RunStarted")
	ce.SetTime(time.Date(2026, 5, 12, 10, 0, 0, 0, time.UTC))
	ce.SetExtension("novarunglobal", "global-1")
	ce.SetExtension("novarun", "run-1")
	return ce
}

func TestFromCloudEvent_AcceptsAFullyAttributedEvent(t *testing.T) {
	e, err := envelope.FromCloudEvent(validEvent())
	require.NoError(t, err)
	assert.Equal(t, "run-1", e.RunID)
	assert.Equal(t, "global-1", e.GlobalRunID)
	assert.False(t, e.StartedAt.IsZero())
}

// FromCloudEvent documented "Returns an error if required fields are absent" but checked only
// the source: an event without time became an envelope with a zero StartedAt, and one without
// the run extensions an envelope with empty run ids. The Python mapper requires all of these.
func TestFromCloudEvent_RefusesAnEventWithoutTime(t *testing.T) {
	ce := cloudevents.NewEvent()
	ce.SetID("01JVXK00000000000000000000")
	ce.SetSource("nova://agent/agent-1")
	ce.SetType("RunStarted")
	ce.SetExtension("novarunglobal", "global-1")
	ce.SetExtension("novarun", "run-1")
	require.True(t, ce.Time().IsZero(), "precondition: the event carries no time")

	e, err := envelope.FromCloudEvent(ce)

	require.Error(t, err)
	assert.Nil(t, e)
	assert.Contains(t, err.Error(), `"time"`)
}

func TestFromCloudEvent_RefusesMissingRunExtensions(t *testing.T) {
	for _, missing := range []string{"novarunglobal", "novarun"} {
		t.Run(missing, func(t *testing.T) {
			ce := cloudevents.NewEvent()
			ce.SetID("01JVXK00000000000000000000")
			ce.SetSource("nova://agent/agent-1")
			ce.SetType("RunStarted")
			ce.SetTime(time.Date(2026, 5, 12, 10, 0, 0, 0, time.UTC))
			for _, ext := range []string{"novarunglobal", "novarun"} {
				if ext != missing {
					ce.SetExtension(ext, "x")
				}
			}

			e, err := envelope.FromCloudEvent(ce)

			require.Error(t, err)
			assert.Nil(t, e)
			assert.Contains(t, err.Error(), missing)
		})
	}
}

// eventWithoutID is validEvent with no id ever set. It cannot be made with SetID(""): the SDK
// (sdk-go v2.16.2 EventContextV1.SetID) refuses an empty id and keeps the previous one.
func eventWithoutID() cloudevents.Event {
	ce := cloudevents.NewEvent()
	ce.SetSource("nova://agent/agent-1")
	ce.SetType("RunStarted")
	ce.SetTime(time.Date(2026, 5, 12, 10, 0, 0, 0, time.UTC))
	ce.SetExtension("novarunglobal", "global-1")
	ce.SetExtension("novarun", "run-1")
	return ce
}

func TestFromCloudEvent_RefusesEmptyIDAndType(t *testing.T) {
	noID := eventWithoutID()
	require.Empty(t, noID.ID(), "precondition: the event carries no id")
	_, err := envelope.FromCloudEvent(noID)
	require.Error(t, err)
	assert.Contains(t, err.Error(), `"id"`)

	noType := validEvent()
	noType.SetType("")
	require.Empty(t, noType.Type(), "precondition: the event carries no type")
	_, err = envelope.FromCloudEvent(noType)
	require.Error(t, err)
	assert.Contains(t, err.Error(), `"type"`)
}

// Any four dash-separated fields used to be copied into TraceID and SpanID, so a traceparent
// of "00-zz-yy-01" produced trace_id "zz". Only a W3C version-00 value is read now.
func TestFromCloudEvent_IgnoresAMalformedTraceparent(t *testing.T) {
	for _, tp := range []string{
		"00-zz-yy-01",
		"00-4BF92F3577B34DA6A3CE929D0E0E4736-00F067AA0BA902B7-01", // uppercase
		"00-4bf92f3577b34da6a3ce929d0e0e47-00f067aa0ba902b7-01",   // short trace-id
		"01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01", // unknown version
		"00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01\n",
	} {
		t.Run(tp, func(t *testing.T) {
			ce := validEvent()
			ce.SetExtension("traceparent", tp)

			e, err := envelope.FromCloudEvent(ce)

			require.NoError(t, err, "a bad traceparent is ignored, not fatal")
			assert.Empty(t, e.TraceID)
			assert.Empty(t, e.SpanID)
		})
	}
}

func TestFromCloudEvent_ReadsAValidTraceparent(t *testing.T) {
	ce := validEvent()
	ce.SetExtension("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00")

	e, err := envelope.FromCloudEvent(ce)

	require.NoError(t, err)
	assert.Equal(t, "4bf92f3577b34da6a3ce929d0e0e4736", e.TraceID)
	assert.Equal(t, "00f067aa0ba902b7", e.SpanID)
}

// ToCloudEvent wrote "00-<TraceID>-<SpanID>-01" for any non-empty ids, so an envelope with a
// malformed id produced an invalid W3C traceparent; ToOTLPLogRecord already drops such ids.
func TestToCloudEvent_OmitsTraceparentForMalformedIDs(t *testing.T) {
	cases := map[string][2]string{
		"non-hex trace":   {"not-a-trace-id-not-a-trace-id-xx", "00f067aa0ba902b7"},
		"short span":      {"4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa"},
		"uppercase trace": {"4BF92F3577B34DA6A3CE929D0E0E4736", "00f067aa0ba902b7"},
		"dash in span":    {"4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa-ba902b"},
	}
	for name, ids := range cases {
		t.Run(name, func(t *testing.T) {
			e := envelope.New("RunStarted", "agent-1", "run-1", "global-1")
			e.TraceID, e.SpanID = ids[0], ids[1]

			ce, err := envelope.ToCloudEvent(e)

			require.NoError(t, err)
			_, has := ce.Extensions()["traceparent"]
			assert.False(t, has, "no traceparent for trace=%q span=%q", ids[0], ids[1])
		})
	}
}

func TestFromCloudEvent_RefusesSpecVersion03(t *testing.T) {
	ce := validEvent()
	ce.SetSpecVersion("0.3")
	require.Equal(t, "0.3", ce.SpecVersion(), "precondition: the event is version 0.3")

	e, err := envelope.FromCloudEvent(ce)

	require.Error(t, err)
	assert.Nil(t, e)
	assert.Contains(t, err.Error(), "specversion")
}

func TestCloudEventRoundTrip_KeepsProducerContextAttributes(t *testing.T) {
	ce := validEvent()
	ce.SetSubject("order-17")
	ce.SetDataSchema("https://example.com/schema/2")
	require.NoError(t, ce.SetData("application/json", []byte(`{"k":"v"}`)))
	ce.SetDataContentType("application/vnd.example+json")

	e, err := envelope.FromCloudEvent(ce)
	require.NoError(t, err)
	// Through the envelope's JSON form, which is what travels between services.
	raw, err := json.Marshal(e)
	require.NoError(t, err)
	var decoded envelope.EventEnvelope
	require.NoError(t, json.Unmarshal(raw, &decoded))

	out, err := envelope.ToCloudEvent(&decoded)

	require.NoError(t, err)
	assert.Equal(t, "order-17", out.Subject())
	assert.Equal(t, "https://example.com/schema/2", out.DataSchema())
	assert.Equal(t, "application/vnd.example+json", out.DataContentType())
}

func TestFromCloudEvent_StoresNoDefaultContextAttributes(t *testing.T) {
	ce := validEvent()
	ce.SetDataContentType("application/json")

	e, err := envelope.FromCloudEvent(ce)
	require.NoError(t, err)
	assert.Nil(t, e.CloudEventsExtensions)

	out, err := envelope.ToCloudEvent(e)
	require.NoError(t, err)
	assert.Empty(t, out.Subject())
	assert.Empty(t, out.DataSchema())
	assert.Equal(t, "application/json", out.DataContentType())
}
