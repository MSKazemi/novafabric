package novasealbatchsigner

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"strings"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/plog/plogotlp"
	otlpcollogspb "go.opentelemetry.io/proto/otlp/collector/logs/v1"
	otlplogspb "go.opentelemetry.io/proto/otlp/logs/v1"
	"google.golang.org/protobuf/proto"

	"github.com/MSKazemi/novafabric/collector/pkg/canonical"
	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
	"github.com/MSKazemi/novafabric/collector/pkg/metrics"
	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
)

// novaSealBatchSignerProcessor implements processor.Logs.  For each
// ResourceLogs in the incoming plog.Logs it:
//
//  1. Converts the pdata representation to a proto *otlplogspb.ResourceLogs.
//  2. Produces canonical bytes via canonical.CanonicalEncode.
//  3. Signs the canonical bytes with the injected novaseal.Signer.
//  4. Writes nova.batch.signature and nova.batch.signing_key_id back into the
//     pdata ResourceLogs.Resource attributes.
//  5. Forwards the annotated plog.Logs to the next consumer.
type novaSealBatchSignerProcessor struct {
	cfg          *Config
	nextConsumer consumer.Logs
	signer       novaseal.Signer
	telemetry    component.TelemetrySettings

	// signLatency is the histogram used to record the per-ResourceLogs signing
	// duration.  May be nil when running in tests without a metrics registry.
	signLatency prometheus.Histogram

	// invalidEnvelopeVersion counts log records rejected due to unknown
	// envelope_version.  May be nil when running in tests without a registry.
	invalidEnvelopeVersion *prometheus.CounterVec

	// keystore supplies the signer at Start when the config names one
	// (local_wal); nil when a signer was injected or fail_open passes through.
	keystore signerSource
}

// signerSource is the part of a NovaSeal keystore the processor needs.
type signerSource interface {
	GetActiveSigner(ctx context.Context) (novaseal.Signer, error)
}

// Capabilities implements processor.Logs.
func (p *novaSealBatchSignerProcessor) Capabilities() consumer.Capabilities {
	return consumer.Capabilities{MutatesData: true}
}

// Start implements component.Component.
func (p *novaSealBatchSignerProcessor) Start(ctx context.Context, _ component.Host) error {
	if p.signer == nil && p.keystore != nil {
		s, err := p.keystore.GetActiveSigner(ctx)
		if errors.Is(err, novaseal.ErrDevKeyInProduction) {
			// Not even with fail_open: the config asks for signatures, and passing
			// production batches on unsigned must be a stated choice (local_wal: false).
			return fmt.Errorf("novaseal_batch_signer: %w: this build has no production signer; "+
				"set local_wal: false and fail_open: true to forward unsigned, or set "+
				"NOVAFABRIC_ENV to another name on a development host", err)
		}
		if err != nil {
			if !p.cfg.FailOpen {
				return fmt.Errorf("novaseal_batch_signer: cannot get a signer: %w", err)
			}
			slog.Warn("novaseal_batch_signer: cannot get a signer; forwarding unsigned (fail_open=true)",
				"error", err)
		} else {
			p.signer = s
		}
	}
	if p.signer == nil {
		slog.Warn("novaseal_batch_signer: no signer configured; forwarding batches UNSIGNED (fail_open=true)")
	}
	return nil
}

// Shutdown implements component.Component.
func (p *novaSealBatchSignerProcessor) Shutdown(_ context.Context) error {
	return nil
}

// ConsumeLogs validates envelope versions, signs each ResourceLogs batch, and
// forwards the annotated plog.Logs to the next consumer.
//
// Envelope validation (BQ-017):
//   - Log records whose JSON body contains envelope_version != "1", or whose
//     nova.envelope_version attribute is not "1", are removed before signing and are never forwarded.  An observable error is emitted
//     via slog and the nova_invalid_envelope_version_total counter.
//
// If signing fails:
//   - fail_open=false → returns an error; the batch is dropped and the next
//     consumer is NOT called. The error is permanent only when the batch cannot
//     be encoded; a failing signer may work on a retry.
//   - fail_open=true  → logs a warning and forwards the unsigned batch.
func (p *novaSealBatchSignerProcessor) ConsumeLogs(ctx context.Context, ld plog.Logs) error {
	if p.signer == nil {
		// No signer configured — pass through (no version validation).
		return p.nextConsumer.ConsumeLogs(ctx, ld)
	}

	// Step 0: reject log records with unknown envelope_version before signing.
	// Records are removed in-place from ld; no valid records → skip signing.
	p.filterInvalidEnvelopeVersions(ld)
	if ld.LogRecordCount() == 0 {
		return nil
	}

	// Convert plog.Logs to OTLP proto for canonical encoding.
	resourceLogs, err := resourceLogsToProto(ld)
	if err != nil {
		if !p.cfg.FailOpen {
			// Permanent: the same batch fails the same way every time, and a client
			// that is told to retry would send it for ever.
			return consumererror.NewPermanent(fmt.Errorf("novaseal_batch_signer: %w", err))
		}
		resourceLogs = encodableResourceLogs(ld)
	}

	// Sign each ResourceLogs independently.
	for i, rl := range resourceLogs {
		if rl == nil {
			continue // fail_open: cannot be encoded, forwarded unsigned
		}
		signErr := p.signResourceLogs(ctx, ld, i, rl)
		if signErr != nil {
			if !p.cfg.FailOpen {
				return fmt.Errorf("novaseal_batch_signer: signing failed (fail_open=false): %w", signErr)
			}
			slog.Warn("novaseal_batch_signer: signing failed, continuing (fail_open=true)",
				"error", signErr,
				"resource_logs_index", i)
		}
	}

	return p.nextConsumer.ConsumeLogs(ctx, ld)
}

// resourceLogsToProto converts ld to OTLP proto messages, one per ResourceLogs.
//
// It fails on a string that is not valid UTF-8: the OTLP receiver accepts one,
// the proto package does not.
func resourceLogsToProto(ld plog.Logs) ([]*otlplogspb.ResourceLogs, error) {
	rawBytes, err := plogotlp.NewExportRequestFromLogs(ld).MarshalProto()
	if err != nil {
		return nil, fmt.Errorf("marshal plog to proto: %w", err)
	}
	var exportReq otlpcollogspb.ExportLogsServiceRequest
	if err := proto.Unmarshal(rawBytes, &exportReq); err != nil {
		return nil, fmt.Errorf("unmarshal proto: %w", err)
	}
	return exportReq.ResourceLogs, nil
}

// encodableResourceLogs converts each ResourceLogs of ld on its own, for
// fail_open: one that cannot be converted is logged and left nil, so it does
// not cost the others their signature. It copies, so it runs only after
// resourceLogsToProto has refused the whole batch.
func encodableResourceLogs(ld plog.Logs) []*otlplogspb.ResourceLogs {
	out := make([]*otlplogspb.ResourceLogs, ld.ResourceLogs().Len())
	for i := range out {
		one := plog.NewLogs()
		ld.ResourceLogs().At(i).CopyTo(one.ResourceLogs().AppendEmpty())
		converted, err := resourceLogsToProto(one)
		if err != nil {
			slog.Warn("novaseal_batch_signer: cannot encode a batch for signing, continuing (fail_open=true)",
				"error", err,
				"resource_logs_index", i)
			continue
		}
		out[i] = converted[0]
	}
	return out
}

// filterInvalidEnvelopeVersions removes log records whose JSON body contains
// envelope_version, or whose attributes contain nova.envelope_version, with a
// value other than envelope.EnvelopeVersion ("1").  Records are dropped
// in-place from ld.  Unknown versions are logged at Error level and counted.
//
// A record that names no version in either place (e.g. plain text) is passed
// through.
func (p *novaSealBatchSignerProcessor) filterInvalidEnvelopeVersions(ld plog.Logs) {
	for i := 0; i < ld.ResourceLogs().Len(); i++ {
		rl := ld.ResourceLogs().At(i)
		for j := 0; j < rl.ScopeLogs().Len(); j++ {
			sl := rl.ScopeLogs().At(j)
			sl.LogRecords().RemoveIf(func(lr plog.LogRecord) bool {
				ver, ok := envelopeVersionFromRecord(lr)
				if !ok || ver == envelope.EnvelopeVersion {
					// envelope.ToOTLPLogRecord writes the version there, not in the body.
					if attr, found := lr.Attributes().Get("nova.envelope_version"); found {
						ver, ok = attr.AsString(), true
					}
				}
				if !ok {
					// No version in the body or the attributes — pass through.
					return false
				}
				if ver == envelope.EnvelopeVersion {
					return false
				}
				// Unknown version: emit observable error and reject.
				slog.Error("novaseal_batch_signer: rejecting record with unknown envelope_version",
					"observed_version", envelopeVersionForLog(ver),
					"expected_version", envelope.EnvelopeVersion,
				)
				label := envelopeVersionLabel(ver)
				if p.invalidEnvelopeVersion != nil {
					p.invalidEnvelopeVersion.WithLabelValues(label).Inc()
				} else {
					metrics.InvalidEnvelopeVersionTotal.WithLabelValues(label).Inc()
				}
				return true // remove this record
			})
		}
	}
}

// otherEnvelopeVersionLabel is the observed_version label for a rejected version that is not
// a short decimal number.
const otherEnvelopeVersionLabel = "other"

// envelopeVersionLabelPattern matches the observed versions kept as their own label value:
// one to three decimal digits, at most 1000 distinct series.
var envelopeVersionLabelPattern = regexp.MustCompile(`^[0-9]{1,3}$`)

// envelopeVersionLabel maps an observed envelope_version to its metric label. The raw value
// comes from the record body, which the sender controls: used as the label it created one
// never-freed Prometheus series per distinct string, so a stream of records with unique
// versions grew the collector's memory without bound. Anything that is not one to three
// digits is counted as "other"; the error log carries the start of the raw value.
func envelopeVersionLabel(ver string) string {
	if envelopeVersionLabelPattern.MatchString(ver) {
		return ver
	}
	return otherEnvelopeVersionLabel
}

// maxLoggedVersionBytes bounds the rejected envelope_version written to the log.
const maxLoggedVersionBytes = 64

// envelopeVersionForLog cuts a rejected version for the error log. The value is whatever the
// sender put there, including a whole JSON object with its content, up to the size of the
// record.
func envelopeVersionForLog(ver string) string {
	if len(ver) <= maxLoggedVersionBytes {
		return ver
	}
	return strings.ToValidUTF8(ver[:maxLoggedVersionBytes], "") + "...(truncated)"
}

// envelopeVersionFromRecord extracts the envelope_version string from a log
// record's body.  Returns ("", false) if the body is not parseable JSON or
// does not contain the envelope_version key.
func envelopeVersionFromRecord(lr plog.LogRecord) (string, bool) {
	body := lr.Body()
	var raw []byte
	switch body.Type() {
	case pcommon.ValueTypeStr:
		raw = []byte(body.Str())
	case pcommon.ValueTypeBytes:
		raw = body.Bytes().AsRaw()
	default:
		return "", false
	}
	var m map[string]json.RawMessage
	if err := json.Unmarshal(raw, &m); err != nil {
		return "", false
	}
	verRaw, ok := m["envelope_version"]
	if !ok {
		return "", false
	}
	var ver string
	if err := json.Unmarshal(verRaw, &ver); err != nil {
		// envelope_version is present but not a string — still observable.
		return string(verRaw), true
	}
	return ver, true
}

// signResourceLogs computes the canonical bytes for rl, calls the signer, and
// writes the signature attributes back into the pdata ResourceLogs at index idx.
func (p *novaSealBatchSignerProcessor) signResourceLogs(
	ctx context.Context,
	ld plog.Logs,
	idx int,
	rl *otlplogspb.ResourceLogs,
) error {
	start := time.Now()

	signCtx, cancel := context.WithTimeout(ctx, p.cfg.Timeout)
	defer cancel()

	canonicalBytes, err := canonical.CanonicalEncode(rl)
	if err != nil {
		p.observeLatency(time.Since(start))
		return fmt.Errorf("canonical encode: %w", err)
	}

	sig, keyID, err := p.signer.Sign(signCtx, canonicalBytes)
	if err != nil {
		p.observeLatency(time.Since(start))
		return fmt.Errorf("signer.Sign: %w", err)
	}

	p.observeLatency(time.Since(start))

	// Write signature back into the pdata ResourceLogs at the same index.
	pdataRL := ld.ResourceLogs().At(idx)
	attrs := pdataRL.Resource().Attributes()
	// PutStr replaces only the first copy of a key. A sender may repeat one, and the
	// verifier reads the last copy, so remove them all. The signature does not cover them.
	attrs.RemoveIf(func(key string, _ pcommon.Value) bool {
		return key == "nova.batch.signature" || key == "nova.batch.signing_key_id"
	})
	attrs.PutStr("nova.batch.signature", base64.StdEncoding.EncodeToString(sig))
	attrs.PutStr("nova.batch.signing_key_id", keyID)
	return nil
}

// observeLatency records the latency histogram, ignoring a nil histogram.
func (p *novaSealBatchSignerProcessor) observeLatency(d time.Duration) {
	if p.signLatency == nil {
		return
	}
	p.signLatency.Observe(d.Seconds())
}

// defaultSignLatency returns the package-level BatchSignLatency histogram.
// It is used in production when no custom registry is injected.
func defaultSignLatency() prometheus.Histogram {
	return metrics.BatchSignLatency
}

// defaultInvalidEnvelopeVersion returns nil so the processor falls back to the
// package-level InvalidEnvelopeVersionTotal counter in production.
func defaultInvalidEnvelopeVersion() *prometheus.CounterVec {
	return nil
}
