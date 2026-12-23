package forwarder

import (
	"context"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/test"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// startDomainServer is a JetStream server with the given domain and, when
// stream is not empty, that stream on "hub.evidence.>".
func startDomainServer(t *testing.T, domain, stream string) string {
	t.Helper()
	opts := natsserver.DefaultTestOptions
	opts.Port = -1
	opts.JetStream = true
	opts.JetStreamDomain = domain
	opts.StoreDir = t.TempDir()
	srv := natsserver.RunServer(&opts)
	t.Cleanup(srv.Shutdown)
	if stream != "" {
		nc, err := nats.Connect(srv.ClientURL())
		require.NoError(t, err)
		t.Cleanup(nc.Close)
		js, err := jetstream.New(nc)
		require.NoError(t, err)
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_, err = js.CreateStream(ctx, jetstream.StreamConfig{Name: stream, Subjects: []string{"hub.evidence.>"}})
		require.NoError(t, err)
	}
	return srv.ClientURL()
}

// Only the named stream in the named domain moves the checkpoint.
func TestPublishCountsOnlyTheDestinationStreamsAck(t *testing.T) {
	for name, c := range map[string]struct {
		serverDomain, serverStream, wantDomain string
		accepted                               bool
	}{
		"the hub":                    {"nova-hub", "HUB", "nova-hub", true},
		"no domain check":            {"", "HUB", "", true},
		"a node's stream, no domain": {"", "HUB", "nova-hub", false},
		"a stream in another domain": {"leaf", "HUB", "nova-hub", false},
		"another stream takes it":    {"nova-hub", "OTHER", "nova-hub", false},
		"nothing holds the subject":  {"nova-hub", "", "nova-hub", false},
	} {
		t.Run(name, func(t *testing.T) {
			url := startDomainServer(t, c.serverDomain, c.serverStream)
			pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: c.wantDomain})
			require.NoError(t, err)
			t.Cleanup(func() { _ = pub.Close() })

			err = pub.Publish("hub.evidence.run", []byte(`{"run_id":"run"}`))

			if c.accepted {
				assert.NoError(t, err)
			} else {
				assert.Error(t, err)
			}
		})
	}
}

// Without CreateStream the publisher creates nothing on the server.
func TestPublisherCreatesNoStreamByDefault(t *testing.T) {
	url := startDomainServer(t, "", "")
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", SubjectPrefix: "hub.evidence"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	nc, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	require.NoError(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_, err = js.Stream(ctx, "HUB")
	assert.ErrorIs(t, err, jetstream.ErrStreamNotFound)
}

// A 1 MiB event does not fit a NATS message once the headers are added. It must
// fail, not be dropped.
func TestPublishRefusesAnEventOverThePayloadLimit(t *testing.T) {
	url := startDomainServer(t, "nova-hub", "HUB")
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	assert.Error(t, pub.Publish("hub.evidence.run", make([]byte, 1<<20)))
}

// A publish that nothing answers is not a delivery: the event may be nowhere.
func TestAPublishWithoutAnAcknowledgementFails(t *testing.T) {
	url := startDomainServer(t, "nova-hub", "")
	nc, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	// A subscriber that never replies, so the server does not say "no responders".
	_, err = nc.Subscribe("hub.evidence.>", func(*nats.Msg) {})
	require.NoError(t, err)
	require.NoError(t, nc.Flush())
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	err = pub.Publish("hub.evidence.run", []byte(`{"run_id":"run"}`))

	assert.ErrorIs(t, err, context.DeadlineExceeded)
}

// Every event a spool writer accepts must still fit a NATS message with the publish headers,
// or the forwarder stops at it for good.
func TestPublishAcceptsTheLargestEventTheSpoolAccepts(t *testing.T) {
	url := startDomainServer(t, "nova-hub", "HUB")
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	assert.NoError(t, pub.Publish("hub.evidence.run", make([]byte, spool.MaxEventBytes)))
}
