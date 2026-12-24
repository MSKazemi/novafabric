package envelope

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	cloudevents "github.com/cloudevents/sdk-go/v2"
)

// traceparentFromEnvelope builds a W3C Trace Context traceparent header value
// from the envelope's TraceID and SpanID.
// Format: "00-<32-hex-trace-id>-<16-hex-span-id>-01"
func traceparentFromEnvelope(e *EventEnvelope) string {
	return fmt.Sprintf("00-%s-%s-01", e.TraceID, e.SpanID)
}

// ToCloudEvent converts an EventEnvelope to a CloudEvents v1.0 event.
//
// Field mapping:
//   - id         ← EventID
//   - source     ← "nova://agent/{AgentID}", the id unescaped, as in Python
//   - type       ← EventType
//   - time       ← StartedAt
//   - specversion = "1.0"
//   - Extension "traceparent" ← W3C traceparent: "00-{TraceID}-{SpanID}-01"
//   - data       ← Payload (raw JSON bytes)
//   - subject, dataschema, datacontenttype ← CloudEventsExtensions, when present
//
// Returns an error if the envelope payload is not valid JSON and is non-empty, or
// [ErrInvalidAgentID] if the schema does not allow the AgentID.
func ToCloudEvent(e *EventEnvelope) (cloudevents.Event, error) {
	if !validAgentID(e.AgentID) {
		return cloudevents.Event{}, ErrInvalidAgentID
	}
	ce := cloudevents.NewEvent()
	ce.SetID(e.EventID)
	// Not SetSource: it parses the string as a URL, so it percent-encoded a
	// non-ASCII id and, for one such as "a%zz", left the source empty. An opaque
	// URL is written as it stands.
	attrs := ce.Context.AsV1() // a copy
	attrs.Source.URL = url.URL{Scheme: "nova", Opaque: "//agent/" + e.AgentID}
	ce.Context = attrs
	ce.SetType(e.EventType)
	ce.SetTime(e.StartedAt)
	ce.SetSpecVersion("1.0")

	// Only well-formed ids make a traceparent, as ToOTLPLogRecord sets TraceId/SpanId only for
	// valid hex of the right length; a malformed value would be an invalid W3C header.
	if traceIDPattern.MatchString(e.TraceID) && spanIDPattern.MatchString(e.SpanID) {
		ce.SetExtension("traceparent", traceparentFromEnvelope(e))
	}

	// Optional extensions for run identifiers.
	if e.GlobalRunID != "" {
		ce.SetExtension("novarunglobal", e.GlobalRunID)
	}
	if e.RunID != "" {
		ce.SetExtension("novarun", e.RunID)
	}
	if e.ParentRunID != nil {
		ce.SetExtension("novaparentrun", *e.ParentRunID)
	}
	if e.BatchSignature != "" {
		ce.SetExtension("novabatchsig", e.BatchSignature)
	}
	if e.BatchSigningKeyID != "" {
		ce.SetExtension("novabatchkid", e.BatchSigningKeyID)
	}
	if e.PayloadHash != "" {
		ce.SetExtension("novapayloadhash", e.PayloadHash)
	}
	if e.EmitterNodeID != "" {
		ce.SetExtension("novaemitter", e.EmitterNodeID)
	}
	if e.ClusterID != nil {
		ce.SetExtension("novacluster", *e.ClusterID)
	}
	if e.TenantID != nil {
		ce.SetExtension("novatenant", *e.TenantID)
	}

	// Set data content type and payload.
	ce.SetDataContentType("application/json")
	if len(e.Payload) > 0 {
		// Validate that payload is JSON before embedding.
		if !json.Valid(e.Payload) {
			return cloudevents.Event{}, fmt.Errorf("envelope: payload is not valid JSON")
		}
		if err := ce.SetData("application/json", []byte(e.Payload)); err != nil {
			return cloudevents.Event{}, fmt.Errorf("envelope: set CloudEvent data: %w", err)
		}
	}

	// A producer's own context attributes, kept by FromCloudEvent. After SetData, which
	// would otherwise overwrite datacontenttype.
	if v, ok := stringExt(e.CloudEventsExtensions, "subject"); ok {
		ce.SetSubject(v)
	}
	if v, ok := stringExt(e.CloudEventsExtensions, "dataschema"); ok {
		ce.SetDataSchema(v)
	}
	if v, ok := stringExt(e.CloudEventsExtensions, "datacontenttype"); ok {
		ce.SetDataContentType(v)
	}

	return ce, nil
}

// ErrInvalidAgentID reports an agent id the envelope schema does not allow:
// empty, or holding whitespace, a control character or invalid UTF-8.
var ErrInvalidAgentID = errors.New("envelope: agent_id must be non-empty UTF-8 without whitespace or control characters")

// validAgentID applies the schema's agent_id pattern, ^[^\s\x00-\x1F]+$, with
// the whitespace the Python model uses (Unicode).
func validAgentID(id string) bool {
	if id == "" || !utf8.ValidString(id) {
		return false
	}
	return !strings.ContainsFunc(id, func(r rune) bool { return r < 0x20 || unicode.IsSpace(r) })
}

// rawSource returns the source as it was written. URL.String percent-encodes what
// the sender did not, which changed a non-ASCII agent id. An empty fragment (a
// trailing '#') is lost when the SDK parses an event and cannot be restored.
func rawSource(u url.URL) string {
	if u.Opaque != "" || u.User != nil {
		return u.String()
	}
	path := u.RawPath // set only when it differs from the default encoding
	if path == "" {
		path = u.EscapedPath()
	}
	s := u.Scheme + "://" + u.Host + path
	if u.ForceQuery || u.RawQuery != "" {
		s += "?" + u.RawQuery
	}
	if u.Fragment != "" {
		fragment := u.RawFragment
		if fragment == "" {
			fragment = u.EscapedFragment()
		}
		s += "#" + fragment
	}
	return s
}

// traceparentPattern is the W3C Trace Context version-00 traceparent: lowercase hex trace-id
// (32) and parent-id (16), any two-hex-digit flags. It is the same pattern the Python mapper
// (src/novafabric/envelope/cloudevents.py, _TRACEPARENT_RE) applies.
var traceparentPattern = regexp.MustCompile(`^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$`)

// traceIDPattern and spanIDPattern are the envelope's trace_id and span_id formats.
var (
	traceIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
	spanIDPattern  = regexp.MustCompile(`^[0-9a-f]{16}$`)
)

// FromCloudEvent reconstructs an EventEnvelope from a CloudEvents event
// produced by [ToCloudEvent].
//
// A subject, a dataschema, and a datacontenttype other than application/json are kept in
// CloudEventsExtensions for [ToCloudEvent].
//
// Returns an error if specversion is not 1.0, as in Python, or if a required attribute is
// absent or empty: id, source, type, time, and
// the novarunglobal and novarun extensions, the same set the Python mapper requires. A
// missing time used to yield a zero StartedAt (which ToOTLPLogRecord then wrote as a
// timestamp in the 24th century) and missing run identifiers an envelope with empty run_id
// and global_run_id. A traceparent that is not a valid W3C version-00 value is ignored, as
// in Python, instead of copying any four dash-separated fields into TraceID and SpanID.
func FromCloudEvent(ce cloudevents.Event) (*EventEnvelope, error) {
	if v := ce.SpecVersion(); v != cloudevents.VersionV1 {
		return nil, fmt.Errorf("envelope: unsupported CloudEvent specversion %q (want %q)", v, cloudevents.VersionV1)
	}
	// Whitespace-only counts as empty, as the SDK's own setters trim before checking.
	if strings.TrimSpace(ce.ID()) == "" {
		return nil, fmt.Errorf("envelope: CloudEvent missing required attribute %q", "id")
	}
	if strings.TrimSpace(ce.Type()) == "" {
		return nil, fmt.Errorf("envelope: CloudEvent missing required attribute %q", "type")
	}
	if ce.Time().IsZero() {
		return nil, fmt.Errorf("envelope: CloudEvent missing required attribute %q", "time")
	}
	for _, ext := range []string{"novarunglobal", "novarun"} {
		if _, ok := stringExt(ce.Extensions(), ext); !ok {
			return nil, fmt.Errorf("envelope: CloudEvent missing required attribute %q", ext)
		}
	}

	e := &EventEnvelope{
		EnvelopeVersion: EnvelopeVersion,
		SchemaVersion:   SchemaVersion,
		EventID:         ce.ID(),
		EventType:       ce.Type(),
		StartedAt:       ce.Time().UTC(),
	}

	// Parse source: "nova://agent/{AgentID}"
	src := rawSource(ce.Context.AsV1().Source.URL)
	const prefix = "nova://agent/"
	if len(src) > len(prefix) && src[:len(prefix)] == prefix {
		e.AgentID = src[len(prefix):]
	} else {
		return nil, fmt.Errorf("envelope: unexpected CloudEvent source %q (want nova://agent/<id>)", src)
	}
	if !validAgentID(e.AgentID) {
		return nil, ErrInvalidAgentID
	}

	// Reconstruct TraceID and SpanID from traceparent extension.
	// Format: "00-<32hex>-<16hex>-<flags>"
	if tp, ok := stringExt(ce.Extensions(), "traceparent"); ok {
		if m := traceparentPattern.FindStringSubmatch(tp); m != nil {
			e.TraceID = m[1]
			e.SpanID = m[2]
		}
	}

	// Optional run identifiers from extensions.
	exts := ce.Extensions()

	if v, ok := stringExt(exts, "novarunglobal"); ok {
		e.GlobalRunID = v
	}
	if v, ok := stringExt(exts, "novarun"); ok {
		e.RunID = v
	}
	if v, ok := stringExt(exts, "novaparentrun"); ok {
		e.ParentRunID = &v
	}
	if v, ok := stringExt(exts, "novabatchsig"); ok {
		e.BatchSignature = v
	}
	if v, ok := stringExt(exts, "novabatchkid"); ok {
		e.BatchSigningKeyID = v
	}
	if v, ok := stringExt(exts, "novapayloadhash"); ok {
		e.PayloadHash = v
	}
	if v, ok := stringExt(exts, "novaemitter"); ok {
		e.EmitterNodeID = v
	}
	if v, ok := stringExt(exts, "novacluster"); ok {
		e.ClusterID = &v
	}
	if v, ok := stringExt(exts, "novatenant"); ok {
		e.TenantID = &v
	}

	// Context attributes without an envelope field. ToCloudEvent sets no dataschema, so
	// any value here is the producer's.
	contentType := ce.DataContentType()
	if contentType == "application/json" {
		contentType = ""
	}
	for name, value := range map[string]string{
		"subject":         ce.Subject(),
		"dataschema":      ce.DataSchema(),
		"datacontenttype": contentType,
	} {
		if value == "" {
			continue
		}
		if e.CloudEventsExtensions == nil {
			e.CloudEventsExtensions = map[string]interface{}{}
		}
		e.CloudEventsExtensions[name] = value
	}

	// Payload from data.
	if ce.Data() != nil && len(ce.Data()) > 0 {
		e.Payload = ce.Data()
	}

	return e, nil
}

// stringExt extracts an extension value as a string from a CloudEvents
// extensions map. Returns ("", false) if absent.
func stringExt(exts map[string]interface{}, key string) (string, bool) {
	v, ok := exts[key]
	if !ok || v == nil {
		return "", false
	}
	s := fmt.Sprintf("%v", v)
	if s == "" {
		return "", false
	}
	return s, true
}
