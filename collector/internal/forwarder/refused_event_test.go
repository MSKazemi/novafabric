package forwarder

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/test"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// An event over the destination's size limit used to stop the forwarder: every restart
// read it again, got the same refusal and exited, so nothing behind it was ever sent.

// limitedServer is a JetStream server holding stream "LIM" on "lim.evidence.>".
func limitedServer(t *testing.T, maxPayload, maxMsgSize int32) (string, jetstream.Stream) {
	t.Helper()
	opts := natsserver.DefaultTestOptions
	opts.Port = -1
	opts.JetStream = true
	opts.StoreDir = t.TempDir()
	if maxPayload > 0 {
		opts.MaxPayload = maxPayload
	}
	srv := natsserver.RunServer(&opts)
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	require.NoError(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	stream, err := js.CreateStream(ctx, jetstream.StreamConfig{
		Name: "LIM", Subjects: []string{"lim.evidence.>"}, MaxMsgSize: maxMsgSize,
	})
	require.NoError(t, err)
	return srv.ClientURL(), stream
}

func setAsideFiles(t *testing.T, dir string) []string {
	t.Helper()
	files, err := filepath.Glob(filepath.Join(dir, "*.unreadable"))
	require.NoError(t, err)
	return files
}

func bigEvent(id string) []byte {
	return []byte(fmt.Sprintf(`{"event_id":%q,"run_id":"big","payload":{"x":%q}}`, id, strings.Repeat("x", 8<<10)))
}

func TestAnEventOverTheDestinationsLimitDoesNotBlockTheOnesBehindIt(t *testing.T) {
	for name, c := range map[string]struct{ maxPayload, maxMsgSize int32 }{
		"the server's max_payload":  {maxPayload: 4 << 10},
		"the stream's max_msg_size": {maxMsgSize: 4 << 10},
	} {
		t.Run(name, func(t *testing.T) {
			url, stream := limitedServer(t, c.maxPayload, c.maxMsgSize)
			pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "LIM"})
			require.NoError(t, err)
			t.Cleanup(func() { _ = pub.Close() })
			dir := t.TempDir()
			ss := openStore(t, dir)
			t.Cleanup(func() { _ = ss.Close() })
			writeEnvelopes(t, ss, "before", 1)
			big := bigEvent("01BIG")
			require.NoError(t, ss.Write(big))
			writeEnvelopes(t, ss, "after", 2)

			forwarded, drained, err := New(ss, pub, "lim.evidence").DrainUntilEmpty(context.Background(), 10, 5)

			require.NoError(t, err)
			assert.True(t, drained)
			assert.Equal(t, 3, forwarded, "the refused event is not counted as sent")
			info, err := stream.Info(context.Background())
			require.NoError(t, err)
			assert.Equal(t, uint64(3), info.State.Msgs)
			kept := setAsideFiles(t, dir)
			require.Len(t, kept, 1, "the refused event is kept")
			raw, err := os.ReadFile(kept[0])
			require.NoError(t, err)
			assert.Contains(t, string(raw), string(big))

			// Re-sending as docs/collector-reference.md says: an empty spool, under a segment
			// name, to a destination that takes the event.
			resend := t.TempDir()
			require.NoError(t, os.Rename(kept[0], filepath.Join(resend, "00000000000000000000.jsonl")))
			again := &fakePublisher{}
			require.NoError(t, New(openStore(t, resend), again, "lim.evidence").DrainBatch(10))
			require.Len(t, again.published, 1)
			assert.Equal(t, string(big), string(again.published[0].event))
		})
	}
}

// refusing refuses every event; it stands for a destination with a limit under all of them.
type refusing struct{ calls int }

func (r *refusing) Publish(string, []byte) error {
	r.calls++
	return fmt.Errorf("%w: too large", spool.ErrEventRefused)
}

// A pass whose events were all refused forwards none, which must not read as "empty".
func TestAPassOfRefusedEventsIsNotTheEndOfTheSpool(t *testing.T) {
	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "r", 3)
	pub := &refusing{}

	forwarded, drained, err := New(ss, pub, "p").DrainUntilEmpty(context.Background(), 1, 10)

	require.NoError(t, err)
	assert.True(t, drained)
	assert.Zero(t, forwarded)
	assert.Equal(t, 3, pub.calls)
	assert.Len(t, setAsideFiles(t, dir), 3)
}

// An event is acknowledged as soon as it is set aside: a later failure in the pass does not
// make the restarted forwarder offer it again.
func TestARefusedEventIsNotOfferedAgainAfterALaterFailure(t *testing.T) {
	dir := t.TempDir()
	ss := openStore(t, dir)
	require.NoError(t, ss.Write(bigEvent("01BIG")))
	writeEnvelopes(t, ss, "after", 1)
	calls := 0
	down := errors.New("unreachable")
	err := ss.Drain(10, func([]byte) error {
		if calls++; calls == 1 {
			return spool.ErrEventRefused
		}
		return down
	})
	require.ErrorIs(t, err, down)

	pub := &fakePublisher{}
	require.NoError(t, New(openStore(t, dir), pub, "p").DrainBatch(10))

	require.Len(t, pub.published, 1)
	assert.Equal(t, "p.after", pub.published[0].subject)
	assert.Len(t, setAsideFiles(t, dir), 1)
}

// Without a place to keep it, a refused event stays the next one to send.
func TestARefusedEventThatCannotBeKeptStaysInTheSpool(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root writes into a read-only directory")
	}
	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "r", 1)
	require.NoError(t, os.Chmod(dir, 0o500))
	t.Cleanup(func() { _ = os.Chmod(dir, 0o700) })

	err := New(ss, &refusing{}, "p").DrainBatch(10)

	require.ErrorIs(t, err, spool.ErrEventRefused)
	require.NoError(t, os.Chmod(dir, 0o700))
	pub := &fakePublisher{}
	require.NoError(t, New(openStore(t, dir), pub, "p").DrainBatch(10))
	assert.Len(t, pub.published, 1)
}

// Only a size refusal is final. A stream that is full may have room later, so its event is
// not set aside.
func TestAFullStreamIsNotARefusalOfTheEvent(t *testing.T) {
	url, _ := limitedServer(t, 0, 0)
	nc, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	require.NoError(t, err)
	_, err = js.UpdateStream(context.Background(), jetstream.StreamConfig{
		Name: "LIM", Subjects: []string{"lim.evidence.>"}, MaxMsgs: 1, Discard: jetstream.DiscardNew,
	})
	require.NoError(t, err)
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "LIM"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	require.NoError(t, pub.Publish("lim.evidence.r", []byte(`{"n":1}`)))

	err = pub.Publish("lim.evidence.r", []byte(`{"n":2}`))

	require.Error(t, err)
	assert.NotErrorIs(t, err, spool.ErrEventRefused)
}

// encoding/json matches struct fields without regard to case, so another key could choose
// the run an event was filed under. No other reader of the envelope does that.
func TestSubjectForTakesTheExactRunIDKeyOnly(t *testing.T) {
	f := New(nil, nil, "p")
	for event, want := range map[string]string{
		`{"run_id":"a","RUN_ID":"b"}`: "p.a",
		`{"RUN_ID":"b","run_id":"a"}`: "p.a",
		`{"Run_Id":"b"}`:              "p.unknown",
		`{"run_id":7}`:                "p.unknown",
		`{"run_id":null}`:             "p.unknown",
		`{"payload":{"run_id":"a"}}`:  "p.unknown",
		`["run_id"]`:                  "p.unknown",
		`null`:                        "p.unknown",
	} {
		assert.Equal(t, want, f.subjectFor([]byte(event)), event)
	}
}
