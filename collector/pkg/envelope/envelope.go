// Package envelope defines the NovaFabric Event Envelope v1 — the canonical
// wire format for all evidence events in the collector tier.
//
// The schema is defined at schemas/event-envelope-v1/envelope-v1.json.
// Every event that flows through the collector is wrapped in an EventEnvelope
// before being serialized to OTLP or CloudEvents.
package envelope

import (
	"bytes"
	"encoding/json"
	"reflect"
	"strings"
	"time"

	"github.com/oklog/ulid/v2"
)

// EnvelopeVersion is the fixed string value for the envelope_version field.
const EnvelopeVersion = "1"

// SchemaVersion is the fixed string value for the schema_version field.
const SchemaVersion = "event-envelope/1"

// EventType enumerates the allowed values for the event_type field.
// See the JSON Schema enum at schemas/event-envelope-v1/envelope-v1.json.
//
// These four values match schemas/event_schema.py::CapsuleEventType 1:1
// (ADR-0220). No production code in this repository constructs an
// EventEnvelope from Go today — the real producer is Python
// (src/novafabric/capture/spool_sink.py, called from capture/orchestrator.py)
// — but the schema's event_type enum also retains six legacy lowercase/
// dotted values (run.start, run.end, model_call, tool_call, span,
// capsule.finalize) for backward compatibility; do not reintroduce them here,
// they were never actually emitted by anything and caused a real
// producer/consumer schema mismatch until ADR-0220 fixed it.
type EventType string

const (
	EventTypeRunStarted   EventType = "RunStarted"
	EventTypeRunCompleted EventType = "RunCompleted"
	EventTypeRunFailed    EventType = "RunFailed"
	EventTypeRunAborted   EventType = "RunAborted"
)

// EventEnvelope is the top-level container for all NovaFabric evidence events.
// It maps 1:1 with the JSON Schema at schemas/event-envelope-v1/envelope-v1.json.
//
// Fields that are nullable in the schema use pointer types. Zero-value strings
// are treated as absent for optional fields that are not nullable (e.g.
// BatchSignature).
type EventEnvelope struct {
	// EnvelopeVersion is always "1". String type allows forward parsers to
	// detect unknown future versions.
	EnvelopeVersion string `json:"envelope_version"`

	// SchemaVersion is always "event-envelope/1".
	SchemaVersion string `json:"schema_version"`

	// EventID is a globally unique ULID generated at the time the event is
	// first assembled. Used as the content-addressable storage key.
	EventID string `json:"event_id"`

	// GlobalRunID is the logical distributed run identifier. All events in the
	// same distributed run share this value. For STANDALONE/PARENT capsules
	// this equals RunID.
	GlobalRunID string `json:"global_run_id"`

	// RunID is the per-process capsule identifier (ULID or UUID v7).
	RunID string `json:"run_id"`

	// ParentRunID is nil for STANDALONE/PARENT capsules and non-nil for
	// WORKER/COORDINATOR capsules.
	ParentRunID *string `json:"parent_run_id"`

	// EventType identifies the kind of event. Must be one of the EventType
	// constants.
	EventType string `json:"event_type"`

	// TraceID is the W3C Trace Context 16-byte trace ID encoded as 32
	// lowercase hex characters.
	TraceID string `json:"trace_id"`

	// SpanID is the W3C Trace Context 8-byte span ID encoded as 16 lowercase
	// hex characters.
	SpanID string `json:"span_id"`

	// AgentID is the stable identifier for the emitting agent or SDK component.
	AgentID string `json:"agent_id"`

	// ClusterID is nil in local/single-machine mode.
	ClusterID *string `json:"cluster_id"`

	// TenantID is nil in single-tenant/local mode.
	TenantID *string `json:"tenant_id"`

	// StartedAt is the event start time in UTC.
	StartedAt time.Time `json:"started_at"`

	// BatchSignature is the base64-encoded Ed25519 detached signature attached
	// by the NovaSeal Batch Processor. Empty string means unsigned.
	BatchSignature string `json:"nova.batch.signature,omitempty"`

	// BatchSigningKeyID is the UUID of the NovaSeal signing key. Empty string
	// means unsigned.
	BatchSigningKeyID string `json:"nova.batch.signing_key_id,omitempty"`

	// Payload is the JSON-encoded event-type-specific payload. The schema of
	// the payload is defined per EventType, not in the envelope. It is raw JSON
	// because the schema makes it an object: a []byte is a base64 string in JSON.
	Payload json.RawMessage `json:"payload,omitempty"`

	// PayloadHash is "sha256:<hex>" over the payload's value, or empty if absent. It is
	// not the hash of the Payload bytes, which differ between writers (Marshal drops
	// whitespace and escapes <, > and &). The hashed form has sorted keys and no
	// whitespace: "payload_hash" in schemas/event-envelope-v1/envelope-v1.md. This
	// package copies the hash; it neither computes nor checks it.
	PayloadHash string `json:"payload_hash,omitempty"`

	// EmitterNodeID is the hostname or node identifier of the emitting node.
	// Empty/nil when unavailable.
	EmitterNodeID string `json:"emitter_node_id,omitempty"`

	// CloudEventsExtensions keeps the CloudEvents attributes that have no envelope field
	// (extensions, and the producer's subject, dataschema and datacontenttype), under the
	// key the Python mapper uses, so that forwarding an event does not lose them. Decoding
	// JSON gives numbers as [json.Number], which keeps every digit.
	CloudEventsExtensions map[string]interface{} `json:"cloudevents_extensions,omitempty"`

	// UnknownFields holds the top-level JSON fields this version does not define, which the
	// schema allows and a service that forwards an envelope must not lose. MarshalJSON
	// writes them again; one named like a defined field is not written. The OTLP and
	// CloudEvents mappings have no place for them.
	UnknownFields map[string]json.RawMessage `json:"-"`
}

// extensionsField is the JSON name of CloudEventsExtensions.
const extensionsField = "cloudevents_extensions"

// definedFields are the JSON names of the EventEnvelope fields.
var definedFields = func() map[string]bool {
	names := map[string]bool{}
	for _, f := range reflect.VisibleFields(reflect.TypeFor[EventEnvelope]()) {
		if name, _, _ := strings.Cut(f.Tag.Get("json"), ","); name != "-" {
			names[name] = true
		}
	}
	return names
}()

// UnmarshalJSON decodes an envelope. A null payload is an absent one, as in the
// Python model; a json.RawMessage would keep the four bytes "null".
//
// Names are matched exactly. encoding/json ignores case, so an unknown "Run_ID" used to
// replace run_id. A cloudevents_extensions that is not an object goes to UnknownFields:
// the schema does not define the field, so any value is allowed.
func (e *EventEnvelope) UnmarshalJSON(data []byte) error {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(data, &fields); err != nil {
		return err
	}
	var defined bytes.Buffer // the received bytes: json.Marshal would rewrite the payload
	defined.WriteByte('{')
	var unknown map[string]json.RawMessage
	for name, value := range fields {
		if !definedFields[name] || (name == extensionsField && value[0] != '{') {
			if unknown == nil {
				unknown = map[string]json.RawMessage{}
			}
			unknown[name] = value
			continue
		}
		if defined.Len() > 1 {
			defined.WriteByte(',')
		}
		defined.WriteString(`"` + name + `":`)
		defined.Write(value)
	}
	defined.WriteByte('}')

	type plain EventEnvelope // without this method
	dec := json.NewDecoder(&defined)
	dec.UseNumber()
	if err := dec.Decode((*plain)(e)); err != nil {
		return err
	}
	e.UnknownFields = unknown
	if string(e.Payload) == "null" {
		e.Payload = nil
	}
	return nil
}

// MarshalJSON encodes an envelope with its UnknownFields.
func (e EventEnvelope) MarshalJSON() ([]byte, error) {
	type plain EventEnvelope // without this method
	out, err := json.Marshal(plain(e))
	if err != nil {
		return nil, err
	}
	unknown := map[string]json.RawMessage{}
	for name, value := range e.UnknownFields {
		if !definedFields[name] || (name == extensionsField && len(e.CloudEventsExtensions) == 0) {
			unknown[name] = value
		}
	}
	if len(unknown) == 0 {
		return out, nil
	}
	rest, err := json.Marshal(unknown)
	if err != nil {
		return nil, err
	}
	out[len(out)-1] = ','
	return append(out, rest[1:]...), nil
}

// New constructs a minimal EventEnvelope with mandatory fields pre-filled.
// The caller is responsible for populating TraceID, SpanID, Payload,
// PayloadHash, and any optional fields before forwarding the envelope.
func New(eventType, agentID, runID, globalRunID string) *EventEnvelope {
	return &EventEnvelope{
		EnvelopeVersion: EnvelopeVersion,
		SchemaVersion:   SchemaVersion,
		EventID:         NewULID(),
		GlobalRunID:     globalRunID,
		RunID:           runID,
		EventType:       eventType,
		AgentID:         agentID,
		StartedAt:       time.Now().UTC(),
	}
}

// NewULID returns a new ULID string, encoded in Crockford Base32. ulid.Make draws its
// entropy from crypto/rand through a mutex-guarded monotonic source, so ids are unique
// across goroutines and strictly increasing within a millisecond (the earlier clock-seeded
// math/rand source was neither unpredictable nor monotonic).
func NewULID() string {
	return ulid.Make().String()
}
