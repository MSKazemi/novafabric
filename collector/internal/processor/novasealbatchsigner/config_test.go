package novasealbatchsigner

import (
	"context"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/confmap"
	"go.opentelemetry.io/collector/consumer/consumertest"
)

// Each batch is signed under context.WithTimeout(ctx, cfg.Timeout). A timeout of 0
// (the "no timeout" value in many OpenTelemetry components) or below gives a context
// that has already expired, so the signer refuses every batch; "validate" used to
// accept such a config.

// loadConfig decodes raw over the defaults the way the collector does for the
// processors: section, then runs the collector's config validation.
func loadConfig(t *testing.T, raw map[string]any) (*Config, error) {
	t.Helper()
	cfg := createDefaultConfig().(*Config)
	require.NoError(t, confmap.NewFromStringMap(raw).Unmarshal(cfg))
	return cfg, confmap.Validate(cfg)
}

func TestConfigDefaultIsValid(t *testing.T) {
	cfg, err := loadConfig(t, map[string]any{})
	require.NoError(t, err)
	assert.Equal(t, 5*time.Second, cfg.Timeout)
}

func TestConfigAcceptsAPositiveTimeout(t *testing.T) {
	cfg, err := loadConfig(t, map[string]any{"timeout": "250ms"})
	require.NoError(t, err)
	assert.Equal(t, 250*time.Millisecond, cfg.Timeout)
}

func TestConfigRejectsATimeoutThatIsNotPositive(t *testing.T) {
	for _, raw := range []string{"0s", "0", "-1s"} {
		_, err := loadConfig(t, map[string]any{"timeout": raw})
		require.Error(t, err, "timeout %q", raw)
		assert.Contains(t, err.Error(), "timeout must be greater than 0", "timeout %q", raw)
	}
}

// What the validation prevents: with a zero timeout, no batch is ever signed.
func TestAZeroTimeoutFailsEverySignature(t *testing.T) {
	sink := &consumertest.LogsSink{}
	p := &novaSealBatchSignerProcessor{
		cfg:          &Config{Timeout: 0},
		nextConsumer: sink,
		signer:       &ctxCheckingSigner{},
	}
	require.Error(t, p.ConsumeLogs(context.Background(), makeTestLogs(1)))
	assert.Empty(t, sink.AllLogs(), "fail_open=false drops the batch")
}

// ctxCheckingSigner fails like novaseal.Ed25519Signer when its context is done.
type ctxCheckingSigner struct{ staticSigner }

func (s *ctxCheckingSigner) Sign(ctx context.Context, _ []byte) ([]byte, string, error) {
	if err := ctx.Err(); err != nil {
		return nil, "", err
	}
	return []byte("sig"), "key-1", nil
}
