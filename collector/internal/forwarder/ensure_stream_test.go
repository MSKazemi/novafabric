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
)

// No build tag: the server is in-process, so CI's plain `go test ./...` runs these.

func runJetStream(t *testing.T) (string, jetstream.JetStream) {
	t.Helper()
	opts := natsserver.DefaultTestOptions
	opts.Port = -1
	opts.JetStream = true
	opts.StoreDir = t.TempDir()
	srv := natsserver.RunServer(&opts)
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	require.NoError(t, err)
	return srv.ClientURL(), js
}

func streamConfig(t *testing.T, js jetstream.JetStream, name string) jetstream.StreamConfig {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	s, err := js.Stream(ctx, name)
	require.NoError(t, err)
	info, err := s.Info(ctx)
	require.NoError(t, err)
	return info.Config
}

func startForwarder(t *testing.T, url, stream, prefix string) {
	t.Helper()
	p, err := NewNATSPublisher(NATSConfig{URL: url, Stream: stream, SubjectPrefix: prefix, CreateStream: true})
	require.NoError(t, err)
	require.NoError(t, p.Close())
}

// An operator's limits on the stream survive the forwarder starting, and starting
// again (a restart). CreateOrUpdateStream with a bare {Name, Subjects} config
// replaced the whole configuration and reset them to unlimited.
func TestCreateStream_KeepsAnOperatorsLimitsAcrossRestarts(t *testing.T) {
	url, js := runJetStream(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := js.CreateStream(ctx, jetstream.StreamConfig{
		Name:     "NOVA",
		Subjects: []string{"nova.>"},
		MaxAge:   24 * time.Hour,
		MaxMsgs:  1000,
		MaxBytes: 1 << 20,
	})
	require.NoError(t, err)
	before := streamConfig(t, js, "NOVA")

	startForwarder(t, url, "NOVA", "nova.events")
	startForwarder(t, url, "NOVA", "nova.events")

	after := streamConfig(t, js, "NOVA")
	assert.Equal(t, 24*time.Hour, after.MaxAge)
	assert.Equal(t, int64(1000), after.MaxMsgs)
	assert.Equal(t, int64(1<<20), after.MaxBytes)
	assert.Equal(t, before.Subjects, after.Subjects)
}

// A missing stream is still created, with the forwarder's subject.
func TestCreateStream_CreatesAMissingStream(t *testing.T) {
	url, js := runJetStream(t)
	startForwarder(t, url, "NOVA", "nova.events")
	assert.Equal(t, []string{"nova.events.>"}, streamConfig(t, js, "NOVA").Subjects)
}

// A stream that does not cover the forwarder's subject gets the subject added;
// every other setting is kept.
func TestCreateStream_AddsTheSubjectAndKeepsTheLimits(t *testing.T) {
	url, js := runJetStream(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := js.CreateStream(ctx, jetstream.StreamConfig{
		Name: "NOVA", Subjects: []string{"other.>"}, MaxAge: time.Hour,
	})
	require.NoError(t, err)

	startForwarder(t, url, "NOVA", "nova.events")

	after := streamConfig(t, js, "NOVA")
	assert.Equal(t, []string{"other.>", "nova.events.>"}, after.Subjects)
	assert.Equal(t, time.Hour, after.MaxAge)
}

// subjectCovers follows NATS wildcards: `*` is one token, `>` one or more
// trailing tokens. A filter covers a subject only if it matches all it matches.
func TestSubjectCovers(t *testing.T) {
	cases := []struct {
		filter, subject string
		want            bool
	}{
		{"nova.events.>", "nova.events.>", true},
		{"nova.>", "nova.events.>", true},
		{">", "nova.events.>", true},
		{"*.events.>", "nova.events.>", true},
		{"nova.*.>", "nova.events.>", true},
		{"nova.events.*", "nova.events.>", false},
		{"nova.*", "nova.events.>", false},
		{"nova.events", "nova.events.>", false},
		{"nova.events.>", "nova.>", false},
		{"other.>", "nova.events.>", false},
		{"nova.events.x.>", "nova.events.>", false},
		{"nova.events.>", "nova.events.*", true},
		{"nova.events.x", "nova.events.*", false},
	}
	for _, c := range cases {
		assert.Equal(t, c.want, subjectCovers(c.filter, c.subject), "%s covers %s", c.filter, c.subject)
	}
}
