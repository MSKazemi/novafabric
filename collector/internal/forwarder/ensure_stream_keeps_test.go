package forwarder

import (
	"context"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The forwarder deletes what the stream acknowledges, so --create-stream must not
// start against a stream that acknowledges an event and then does not keep it.
func TestCreateStream_RefusesAStreamThatDropsAcknowledgedEvents(t *testing.T) {
	for name, c := range map[string]struct {
		cfg    jetstream.StreamConfig
		reason string
	}{
		"interest retention": {jetstream.StreamConfig{Retention: jetstream.InterestPolicy}, "interest retention"},
		"per-subject limit":  {jetstream.StreamConfig{MaxMsgsPerSubject: 1}, "1 message(s) per subject"},
		"memory storage":     {jetstream.StreamConfig{Storage: jetstream.MemoryStorage}, "memory storage"},
	} {
		// Covered or not: a refused stream is not changed either.
		for _, subject := range []string{"nova.>", "other.>"} {
			t.Run(name+" on "+subject, func(t *testing.T) {
				url, js := runJetStream(t)
				ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
				defer cancel()
				cfg := c.cfg
				cfg.Name, cfg.Subjects = "NOVA", []string{subject}
				_, err := js.CreateStream(ctx, cfg)
				require.NoError(t, err)

				p, err := NewNATSPublisher(NATSConfig{
					URL: url, Stream: "NOVA", SubjectPrefix: "nova.events", CreateStream: true,
				})

				if p != nil {
					_ = p.Close()
				}
				require.ErrorIs(t, err, ErrStreamDropsEvents)
				assert.ErrorContains(t, err, c.reason)
				assert.Equal(t, []string{subject}, streamConfig(t, js, "NOVA").Subjects)
			})
		}
	}
}

// A work queue keeps each event until a consumer has taken it: not a loss.
func TestCreateStream_AcceptsAWorkQueueStream(t *testing.T) {
	url, js := runJetStream(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := js.CreateStream(ctx, jetstream.StreamConfig{
		Name: "NOVA", Subjects: []string{"nova.>"}, Retention: jetstream.WorkQueuePolicy,
	})
	require.NoError(t, err)

	startForwarder(t, url, "NOVA", "nova.events")
}
