package novasealbatchsigner

import (
	"context"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/consumer/consumertest"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/plog/plogotlp"
	otlpcollogspb "go.opentelemetry.io/proto/otlp/collector/logs/v1"
	otlpcommonpb "go.opentelemetry.io/proto/otlp/common/v1"
	"google.golang.org/protobuf/proto"

	"github.com/MSKazemi/novafabric/collector/internal/verifier"
	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
)

func newTestSigner(t *testing.T) *novaseal.Ed25519Signer {
	t.Helper()
	_, priv, err := novaseal.GenerateEd25519KeyPair()
	require.NoError(t, err)
	signer, err := novaseal.NewEd25519Signer("key-1", priv)
	require.NoError(t, err)
	return signer
}

// toProto and fromProto carry a batch over the wire as an OTLP client and the
// next hop do.
func toProto(t *testing.T, ld plog.Logs) *otlpcollogspb.ExportLogsServiceRequest {
	t.Helper()
	raw, err := plogotlp.NewExportRequestFromLogs(ld).MarshalProto()
	require.NoError(t, err)
	req := &otlpcollogspb.ExportLogsServiceRequest{}
	require.NoError(t, proto.Unmarshal(raw, req))
	return req
}

func fromProto(t *testing.T, req *otlpcollogspb.ExportLogsServiceRequest) plog.Logs {
	t.Helper()
	raw, err := proto.Marshal(req)
	require.NoError(t, err)
	out := plogotlp.NewExportRequest()
	require.NoError(t, out.UnmarshalProto(raw))
	return out.Logs()
}

// A sender can repeat a signing attribute. Only the first copy was overwritten
// and the verifier reads the last, so a batch reported as signed was INVALID.
func TestProcessor_RepeatedSigningAttributesStillVerify(t *testing.T) {
	for _, key := range []string{"nova.batch.signature", "nova.batch.signing_key_id"} {
		t.Run(key, func(t *testing.T) {
			in := toProto(t, makeTestLogs(1))
			for i := 0; i < 2; i++ {
				in.ResourceLogs[0].Resource.Attributes = append(in.ResourceLogs[0].Resource.Attributes,
					&otlpcommonpb.KeyValue{Key: key, Value: &otlpcommonpb.AnyValue{
						Value: &otlpcommonpb.AnyValue_StringValue{StringValue: "from-the-sender"}}})
			}
			signer := newTestSigner(t)
			sink := &consumertest.LogsSink{}
			require.NoError(t, buildProcessor(signer, false, sink).ConsumeLogs(context.Background(), fromProto(t, in)))

			require.Len(t, sink.AllLogs(), 1)
			result := verifier.VerifyResourceLogs(context.Background(), toProto(t, sink.AllLogs()[0]).ResourceLogs[0], signer)
			assert.True(t, result.Valid, "the forwarded batch does not verify: %s", result.Error)
		})
	}
}
