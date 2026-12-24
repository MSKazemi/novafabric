package novasealbatchsigner

import (
	"context"
	"errors"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/consumer/consumertest"
)

// The OTLP receiver answers "unavailable, try again" for an error that is not
// permanent, so a client sent a batch that can never be encoded again and again.
func TestProcessor_OnlyAnEncodingErrorIsPermanent(t *testing.T) {
	sink := &consumertest.LogsSink{}
	err := buildProcessor(newTestSigner(t), false, sink).ConsumeLogs(context.Background(), logsWithInvalidUTF8(t))
	require.Error(t, err)
	assert.True(t, consumererror.IsPermanent(err), "a retry cannot fix invalid UTF-8")

	unavailable := &staticSigner{err: errors.New("KMS unavailable")}
	err = buildProcessor(unavailable, false, sink).ConsumeLogs(context.Background(), makeTestLogs(1))
	require.Error(t, err)
	assert.False(t, consumererror.IsPermanent(err), "a retry can fix a signing failure")
}
