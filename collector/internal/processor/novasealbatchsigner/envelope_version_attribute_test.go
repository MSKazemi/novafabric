package novasealbatchsigner

import (
	"context"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/consumer/consumertest"
	otlpcollogspb "go.opentelemetry.io/proto/otlp/collector/logs/v1"
	otlplogspb "go.opentelemetry.io/proto/otlp/logs/v1"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
)

// ToOTLPLogRecord puts the envelope version in an attribute and only the payload
// in the body, so the filter, which read the body alone, signed any version.
func TestProcessor_RejectsAnUnknownVersionInTheAttribute(t *testing.T) {
	for version, want := range map[string]int{"1": 1, "2": 0} {
		for name, payload := range map[string][]byte{"payload": []byte(`{"a":1}`), "no payload": nil} {
			t.Run(version+" "+name, func(t *testing.T) {
				e := envelope.New("RunStarted", "agent", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FAV")
				e.EnvelopeVersion = version
				e.Payload = payload
				in := fromProto(t, &otlpcollogspb.ExportLogsServiceRequest{ResourceLogs: []*otlplogspb.ResourceLogs{{
					ScopeLogs: []*otlplogspb.ScopeLogs{{LogRecords: []*otlplogspb.LogRecord{envelope.ToOTLPLogRecord(e)}}}}}})

				sink := &consumertest.LogsSink{}
				require.NoError(t, buildProcessor(newTestSigner(t), false, sink).ConsumeLogs(context.Background(), in))
				assert.Equal(t, want, sink.LogRecordCount())
			})
		}
	}
}
