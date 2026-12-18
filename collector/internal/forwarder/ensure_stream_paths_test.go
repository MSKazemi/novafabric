package forwarder

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// fakeJetStream answers the three calls ensureStream makes. Any other method
// of the embedded interface panics, so a test notices an unexpected call.
type fakeJetStream struct {
	jetstream.JetStream
	streamErrs []error // returned by successive Stream calls; nil = the stream
	createErr  error
	stream     *fakeStream
	updated    *jetstream.StreamConfig
	calls      []string
}

func (f *fakeJetStream) Stream(_ context.Context, _ string) (jetstream.Stream, error) {
	f.calls = append(f.calls, "Stream")
	err := f.streamErrs[0]
	f.streamErrs = f.streamErrs[1:]
	if err != nil {
		return nil, err
	}
	return f.stream, nil
}

func (f *fakeJetStream) CreateStream(_ context.Context, _ jetstream.StreamConfig) (jetstream.Stream, error) {
	f.calls = append(f.calls, "CreateStream")
	return nil, f.createErr
}

func (f *fakeJetStream) UpdateStream(_ context.Context, cfg jetstream.StreamConfig) (jetstream.Stream, error) {
	f.calls = append(f.calls, "UpdateStream")
	f.updated = &cfg
	return f.stream, nil
}

type fakeStream struct {
	jetstream.Stream
	cfg jetstream.StreamConfig
}

func (s *fakeStream) Info(_ context.Context, _ ...jetstream.StreamInfoOpt) (*jetstream.StreamInfo, error) {
	return &jetstream.StreamInfo{Config: s.cfg}, nil
}

// Another forwarder creates the stream between our lookup and our create: the
// stream it made is treated as existing, and its limits are kept.
func TestEnsureStream_AStreamCreatedConcurrentlyIsTreatedAsExisting(t *testing.T) {
	js := &fakeJetStream{
		streamErrs: []error{jetstream.ErrStreamNotFound, nil},
		createErr:  jetstream.ErrStreamNameAlreadyInUse,
		stream: &fakeStream{cfg: jetstream.StreamConfig{
			Name: "NOVA", Subjects: []string{"other.>"}, MaxAge: time.Hour,
		}},
	}

	require.NoError(t, ensureStream(context.Background(), js, "NOVA", "nova.events.>"))

	assert.Equal(t, []string{"Stream", "CreateStream", "Stream", "UpdateStream"}, js.calls)
	require.NotNil(t, js.updated)
	assert.Equal(t, []string{"other.>", "nova.events.>"}, js.updated.Subjects)
	assert.Equal(t, time.Hour, js.updated.MaxAge)
}

// The concurrent stream already covers the subject: nothing is updated.
func TestEnsureStream_AConcurrentStreamThatCoversTheSubjectIsLeftAlone(t *testing.T) {
	js := &fakeJetStream{
		streamErrs: []error{jetstream.ErrStreamNotFound, nil},
		createErr:  jetstream.ErrStreamNameAlreadyInUse,
		stream:     &fakeStream{cfg: jetstream.StreamConfig{Name: "NOVA", Subjects: []string{"nova.>"}}},
	}

	require.NoError(t, ensureStream(context.Background(), js, "NOVA", "nova.events.>"))

	assert.Equal(t, []string{"Stream", "CreateStream", "Stream"}, js.calls)
	assert.Nil(t, js.updated)
}

// A lookup that fails for any reason other than "not found" is returned, and
// nothing is created or updated.
func TestEnsureStream_ALookupErrorIsReturned(t *testing.T) {
	boom := errors.New("jetstream not enabled for account")
	js := &fakeJetStream{streamErrs: []error{boom}}

	err := ensureStream(context.Background(), js, "NOVA", "nova.events.>")

	require.ErrorIs(t, err, boom)
	assert.Equal(t, []string{"Stream"}, js.calls)
}

// A create that fails for any reason other than "name in use" is returned.
func TestEnsureStream_ACreateErrorIsReturned(t *testing.T) {
	boom := errors.New("insufficient resources")
	js := &fakeJetStream{streamErrs: []error{jetstream.ErrStreamNotFound}, createErr: boom}

	err := ensureStream(context.Background(), js, "NOVA", "nova.events.>")

	require.ErrorIs(t, err, boom)
	assert.Equal(t, []string{"Stream", "CreateStream"}, js.calls)
}
