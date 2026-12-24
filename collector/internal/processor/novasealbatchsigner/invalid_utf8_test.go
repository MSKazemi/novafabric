package novasealbatchsigner

import (
	"context"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/consumer/consumertest"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/plog/plogotlp"

	"github.com/MSKazemi/novafabric/collector/internal/verifier"
)

// logsWithInvalidUTF8 is a batch of three ResourceLogs whose second one holds a
// Latin-1 string, as the OTLP receiver delivers it: pdata does not check UTF-8.
func logsWithInvalidUTF8(t *testing.T) plog.Logs {
	t.Helper()
	ld := makeTestLogs(3)
	ld.ResourceLogs().At(1).ScopeLogs().At(0).LogRecords().At(0).Body().SetStr("caf\xe9")
	raw, err := plogotlp.NewExportRequestFromLogs(ld).MarshalProto()
	require.NoError(t, err)
	req := plogotlp.NewExportRequest()
	require.NoError(t, req.UnmarshalProto(raw), "the receiver accepts the batch")
	return req.Logs()
}

// With fail_open the batch goes on, and only the ResourceLogs that cannot be
// encoded is unsigned. It used to be refused whole, losing every sender's records.
func TestProcessor_FailOpenForwardsABatchWithInvalidUTF8(t *testing.T) {
	signer := newTestSigner(t)
	sink := &consumertest.LogsSink{}
	require.NoError(t, buildProcessor(signer, true, sink).ConsumeLogs(context.Background(), logsWithInvalidUTF8(t)))
	require.Equal(t, 3, sink.LogRecordCount())

	out := sink.AllLogs()[0]
	_, signed := out.ResourceLogs().At(1).Resource().Attributes().Get("nova.batch.signature")
	assert.False(t, signed)
	for _, i := range []int{0, 2} {
		one := plog.NewLogs()
		out.ResourceLogs().At(i).CopyTo(one.ResourceLogs().AppendEmpty())
		result := verifier.VerifyResourceLogs(context.Background(), toProto(t, one).ResourceLogs[0], signer)
		assert.True(t, result.Valid, "ResourceLogs[%d]: %s", i, result.Error)
	}
}

func TestProcessor_FailClosedRefusesABatchWithInvalidUTF8(t *testing.T) {
	sink := &consumertest.LogsSink{}
	err := buildProcessor(newTestSigner(t), false, sink).ConsumeLogs(context.Background(), logsWithInvalidUTF8(t))
	require.ErrorContains(t, err, "invalid UTF-8")
	assert.Zero(t, sink.LogRecordCount())
}
