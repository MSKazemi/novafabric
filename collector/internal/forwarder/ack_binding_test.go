package forwarder

import (
	"context"
	"encoding/hex"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	natsserver "github.com/nats-io/nats-server/v2/test"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// startHub is a JetStream server in the domain "nova-hub" with the stream HUB on
// "hub.evidence.>". It returns the server, so a test can read what the server
// advertises about each connection's subscriptions.
func startHub(t *testing.T) *server.Server {
	t.Helper()
	opts := natsserver.DefaultTestOptions
	opts.Port = -1
	opts.JetStream = true
	opts.JetStreamDomain = "nova-hub"
	opts.StoreDir = t.TempDir()
	srv := natsserver.RunServer(&opts)
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	require.NoError(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_, err = js.CreateStream(ctx, jetstream.StreamConfig{Name: "HUB", Subjects: []string{"hub.evidence.>"}})
	require.NoError(t, err)
	return srv
}

// replyWatcher records the subject of every message sent to an inbox on the
// server: what another client allowed to subscribe to "_INBOX.>" sees.
type replyWatcher struct {
	mu       sync.Mutex
	subjects []string
}

func watchReplies(t *testing.T, url string) *replyWatcher {
	t.Helper()
	nc, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(nc.Close)
	w := &replyWatcher{}
	_, err = nc.Subscribe("_INBOX.>", func(m *nats.Msg) {
		w.mu.Lock()
		w.subjects = append(w.subjects, m.Subject)
		w.mu.Unlock()
	})
	require.NoError(t, err)
	require.NoError(t, nc.Flush())
	return w
}

func (w *replyWatcher) seen() []string {
	w.mu.Lock()
	defer w.mu.Unlock()
	return append([]string(nil), w.subjects...)
}

// forwarderSubscriptions is the subscription list the server holds for the
// forwarder's connection: what it advertises to the rest of the system.
func forwarderSubscriptions(t *testing.T, srv *server.Server) []string {
	t.Helper()
	connz, err := srv.Connz(&server.ConnzOptions{Subscriptions: true})
	require.NoError(t, err)
	var subs []string
	for _, c := range connz.Conns {
		if c.Name == "novafabric-spool-forwarder" {
			subs = append(subs, c.Subs...)
		}
	}
	require.NotEmpty(t, subs, "the forwarder's connection has no subscription")
	return subs
}

// Each publish waits on its own reply subject, whose last token holds at least
// 128 random bits, so neither an earlier acknowledgement nor the connection's
// subscription tells another client where the next one goes.
func TestEachPublishWaitsOnItsOwnUnpredictableReplySubject(t *testing.T) {
	srv := startHub(t)
	watcher := watchReplies(t, srv.ClientURL())
	pub, err := NewNATSPublisher(NATSConfig{URL: srv.ClientURL(), Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	const publishes = 20
	for i := 0; i < publishes; i++ {
		require.NoError(t, pub.Publish("hub.evidence.run", []byte(fmt.Sprintf(`{"run_id":"run","seq":%d}`, i))))
	}

	require.Eventually(t, func() bool { return len(watcher.seen()) == publishes }, 5*time.Second, 10*time.Millisecond)
	tokens := map[string]bool{}
	for _, subject := range watcher.seen() {
		token := subject[strings.LastIndexByte(subject, '.')+1:]
		raw, err := hex.DecodeString(token)
		require.NoError(t, err, "reply token %q is not hex", token)
		assert.GreaterOrEqual(t, len(raw), 16, "reply token %q holds fewer than 128 bits", token)
		assert.False(t, tokens[token], "reply token %q used twice", token)
		tokens[token] = true
	}
}

// An acknowledgement that the hub genuinely gave for another client's publish,
// sent to the forwarder's inbox while its own publish waits, does not count:
// the publish fails and the event stays in the spool.
func TestAnAcknowledgementForAnotherPublishDoesNotDeleteTheEvent(t *testing.T) {
	srv := startHub(t)
	url := srv.ClientURL()
	watcher := watchReplies(t, url)
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	pub.timeout = time.Second

	// One delivered publish, so the inbox and an earlier reply subject are known.
	require.NoError(t, pub.Publish("hub.evidence.run", []byte(`{"run_id":"run"}`)))
	require.Eventually(t, func() bool { return len(watcher.seen()) == 1 }, 5*time.Second, 10*time.Millisecond)

	// The next event goes to a subject the stream does not hold; a subscriber
	// takes it without answering, so the forwarder waits for an acknowledgement.
	other, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(other.Close)
	waiting := make(chan struct{}, 1)
	_, err = other.Subscribe("hub.unstored.>", func(*nats.Msg) { waiting <- struct{}{} })
	require.NoError(t, err)
	require.NoError(t, other.Flush())

	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "pending", 1)
	drained := make(chan error, 1)
	go func() { drained <- New(ss, pub, "hub.unstored").DrainBatch(10) }()

	select {
	case <-waiting:
	case <-time.After(5 * time.Second):
		t.Fatal("the forwarder's publish did not arrive")
	}

	// Every reply subject the other client can name from what it has seen: the
	// earlier acknowledgement's subject, and each subscription with that token.
	earlier := watcher.seen()[0]
	earlierToken := earlier[strings.LastIndexByte(earlier, '.')+1:]
	candidates := []string{earlier}
	for _, sub := range forwarderSubscriptions(t, srv) {
		candidates = append(candidates, strings.Replace(sub, "*", earlierToken, 1), strings.Replace(sub, "*", "1", 1))
	}
	for i, reply := range candidates {
		if strings.ContainsAny(reply, "*>") {
			continue
		}
		require.NoError(t, other.PublishMsg(&nats.Msg{
			Subject: "hub.evidence.other",
			Reply:   reply,
			Data:    []byte(fmt.Sprintf(`{"run_id":"other","n":%d}`, i)),
		}))
	}
	require.NoError(t, other.Flush())

	select {
	case err := <-drained:
		require.Error(t, err, "an acknowledgement for another publish was taken as this event's")
	case <-time.After(15 * time.Second):
		t.Fatal("the drain did not return")
	}
	require.NoError(t, ss.Close())

	// The hub did acknowledge the other client's events, to those subjects.
	js, err := jetstream.New(other)
	require.NoError(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	stream, err := js.Stream(ctx, "HUB")
	require.NoError(t, err)
	info, err := stream.Info(ctx)
	require.NoError(t, err)
	assert.Greater(t, info.State.Msgs, uint64(1))

	// The forwarder's event is still in the spool.
	reopened := openStore(t, dir)
	t.Cleanup(func() { _ = reopened.Close() })
	fake := &fakePublisher{}
	require.NoError(t, New(reopened, fake, "hub.unstored").DrainBatch(10))
	require.Len(t, fake.published, 1)
	assert.Contains(t, string(fake.published[0].event), `"run_id":"pending"`)
}

// Messages on the forwarder's inbox that are not the reply to this publish are
// skipped, and the acknowledgement that is still counts.
func TestOtherMessagesOnTheInboxAreSkipped(t *testing.T) {
	srv := startHub(t)
	url := srv.ClientURL()
	hub, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(hub.Close)
	// A responder that first writes to a sibling of the reply subject, then
	// answers the reply subject itself with an acknowledgement from HUB.
	_, err = hub.Subscribe("hub.relay.>", func(m *nats.Msg) {
		sibling := m.Reply[:strings.LastIndexByte(m.Reply, '.')+1] + "sibling"
		_ = hub.Publish(sibling, []byte(`{"stream":"HUB","domain":"nova-hub","seq":99}`))
		_ = hub.Flush()
		_ = m.Respond([]byte(`{"stream":"HUB","domain":"nova-hub","seq":1}`))
	})
	require.NoError(t, err)
	require.NoError(t, hub.Flush())

	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })

	assert.NoError(t, pub.Publish("hub.relay.run", []byte(`{"run_id":"run"}`)))
}

// silentSubscriber takes every message on subject without answering it, so a
// publish there waits for an acknowledgement; each message's reply subject is
// sent on the returned channel.
func silentSubscriber(t *testing.T, nc *nats.Conn, subject string) <-chan string {
	t.Helper()
	replies := make(chan string, 16)
	_, err := nc.Subscribe(subject, func(m *nats.Msg) { replies <- m.Reply })
	require.NoError(t, err)
	require.NoError(t, nc.Flush())
	return replies
}

// spooled is what is still in the spool at dir: the events a restarted
// forwarder would send. It drains a copy, so dir is left as it is.
func spooled(t *testing.T, dir string) []string {
	t.Helper()
	copied := filepath.Join(t.TempDir(), "spool")
	require.NoError(t, os.CopyFS(copied, os.DirFS(dir)))
	ss := openStore(t, copied)
	defer func() { _ = ss.Close() }()
	fake := &fakePublisher{}
	require.NoError(t, New(ss, fake, "hub.check").DrainBatch(100))
	events := make([]string, 0, len(fake.published))
	for _, p := range fake.published {
		events = append(events, string(p.event))
	}
	return events
}

// A flood of messages on the inbox, none of them on the pending reply subject,
// never counts as an acknowledgement: the drain fails within the publish
// deadline and every event stays in the spool. The inbox's pending limit is
// lowered to one message here, so the flood also overruns it and nats.go drops
// messages on the way. (Not red first: the earlier code also ignored them.)
func TestAFloodOnTheInboxKeepsEveryEvent(t *testing.T) {
	srv := startHub(t)
	url := srv.ClientURL()
	other, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(other.Close)
	replies := silentSubscriber(t, other, "hub.unstored.>")
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	pub.timeout = time.Second
	require.NoError(t, pub.acks.SetPendingLimits(1, -1))

	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "flooded", 3)
	done := make(chan error, 1)
	start := time.Now()
	go func() { done <- New(ss, pub, "hub.unstored").DrainBatch(10) }()
	reply := <-replies
	inbox := reply[:strings.LastIndexByte(reply, '.')+1]
	ack := []byte(`{"stream":"HUB","domain":"nova-hub","seq":1}`)
	for i := 0; i < 3*inboxPendingMsgs; i++ {
		require.NoError(t, other.Publish(fmt.Sprintf("%s%d", inbox, i), ack))
	}
	require.NoError(t, other.Flush())

	select {
	case err := <-done:
		assert.ErrorIs(t, err, context.DeadlineExceeded)
		assert.Less(t, time.Since(start), pub.timeout+2*time.Second)
	case <-time.After(pub.timeout + 5*time.Second):
		t.Fatal("the publish outlived its deadline")
	}
	dropped, err := pub.acks.Dropped()
	require.NoError(t, err)
	assert.Positive(t, dropped, "control: the flood overran the inbox")
	require.NoError(t, ss.Close())
	assert.Len(t, spooled(t, dir), 3)
}

// When the inbox is over its pending limit, nats.go drops what arrives, the
// event's own acknowledgement included. The publish then fails and the event
// stays in the spool. The byte limit here is below one acknowledgement, so the
// genuine acknowledgement from HUB is always the one dropped. (Not red first:
// the earlier code set no limit of its own.)
func TestAnAcknowledgementDroppedOverTheInboxLimitKeepsTheEvent(t *testing.T) {
	assert.Positive(t, inboxPendingMsgs)
	assert.Positive(t, inboxPendingBytes)
	srv := startHub(t)
	pub, err := NewNATSPublisher(NATSConfig{URL: srv.ClientURL(), Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	pub.timeout = 500 * time.Millisecond
	msgs, bytes, err := pub.acks.PendingLimits()
	require.NoError(t, err)
	assert.Equal(t, inboxPendingMsgs, msgs)
	assert.Equal(t, inboxPendingBytes, bytes)
	require.NoError(t, pub.acks.SetPendingLimits(inboxPendingMsgs, 8))

	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "overflow", 1)

	err = New(ss, pub, "hub.evidence").DrainBatch(10)

	assert.ErrorIs(t, err, context.DeadlineExceeded)
	dropped, derr := pub.acks.Dropped()
	require.NoError(t, derr)
	assert.Positive(t, dropped, "control: the acknowledgement reached the inbox and was dropped")
	require.NoError(t, ss.Close())
	assert.Len(t, spooled(t, dir), 1)
}

// A publish in flight when the server goes away is not acknowledged by the
// server that comes back: it fails and the event stays in the spool. The next
// drain sends it again and it is deleted on its own acknowledgement. (Not red
// first: the earlier code behaved the same.)
func TestAPublishInFlightAcrossAReconnectKeepsItsEvent(t *testing.T) {
	opts := natsserver.DefaultTestOptions
	opts.Port = -1
	opts.JetStream = true
	opts.JetStreamDomain = "nova-hub"
	opts.StoreDir = t.TempDir()
	srv := natsserver.RunServer(&opts)
	port := srv.Addr().(*net.TCPAddr).Port
	url := srv.ClientURL()
	// No stream yet: a subscriber takes the publish and never answers.
	other, err := nats.Connect(url)
	require.NoError(t, err)
	replies := silentSubscriber(t, other, "hub.evidence.>")
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	pub.timeout = 4 * time.Second

	dir := t.TempDir()
	ss := openStore(t, dir)
	writeEnvelopes(t, ss, "inflight", 1)
	done := make(chan error, 1)
	go func() { done <- New(ss, pub, "hub.evidence").DrainBatch(10) }()
	select {
	case <-replies:
	case <-time.After(5 * time.Second):
		t.Fatal("the publish did not arrive")
	}

	other.Close()
	srv.Shutdown()
	srv.WaitForShutdown()
	opts.Port = port
	restarted := natsserver.RunServer(&opts)
	t.Cleanup(restarted.Shutdown)
	admin, err := nats.Connect(restarted.ClientURL())
	require.NoError(t, err)
	t.Cleanup(admin.Close)
	js, err := jetstream.New(admin)
	require.NoError(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	stream, err := js.CreateStream(ctx, jetstream.StreamConfig{Name: "HUB", Subjects: []string{"hub.evidence.>"}})
	require.NoError(t, err)

	select {
	case err := <-done:
		require.Error(t, err, "a publish the restarted server never saw was taken as delivered")
	case <-time.After(pub.timeout + 5*time.Second):
		t.Fatal("the drain did not return")
	}
	require.NoError(t, ss.Close())
	require.Len(t, spooled(t, dir), 1)

	require.Eventually(t, func() bool { return pub.nc.Status() == nats.CONNECTED }, 10*time.Second, 50*time.Millisecond)
	again := openStore(t, dir)
	t.Cleanup(func() { _ = again.Close() })
	require.NoError(t, New(again, pub, "hub.evidence").DrainBatch(10))
	info, err := stream.Info(ctx)
	require.NoError(t, err)
	assert.Equal(t, uint64(1), info.State.Msgs)
}

// An acknowledgement for a publish that already timed out does not complete
// the next one.
func TestALateAcknowledgementDoesNotCompleteTheNextPublish(t *testing.T) {
	srv := startHub(t)
	url := srv.ClientURL()
	other, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(other.Close)
	replies := silentSubscriber(t, other, "hub.unstored.>")
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	pub.timeout = 500 * time.Millisecond

	assert.ErrorIs(t, pub.Publish("hub.unstored.run", []byte(`{"run_id":"run","n":1}`)), context.DeadlineExceeded)
	earlier := <-replies

	done := make(chan error, 1)
	go func() { done <- pub.Publish("hub.unstored.run", []byte(`{"run_id":"run","n":2}`)) }()
	<-replies
	require.NoError(t, other.Publish(earlier, []byte(`{"stream":"HUB","domain":"nova-hub","seq":1}`)))
	require.NoError(t, other.Flush())

	assert.ErrorIs(t, <-done, context.DeadlineExceeded)
}

// After the connection to the server is lost and comes back, the inbox
// subscription is restored and acknowledgements arrive again.
func TestPublishWorksAfterAReconnect(t *testing.T) {
	opts := natsserver.DefaultTestOptions
	opts.Port = -1
	opts.JetStream = true
	opts.JetStreamDomain = "nova-hub"
	opts.StoreDir = t.TempDir()
	srv := natsserver.RunServer(&opts)
	port := srv.Addr().(*net.TCPAddr).Port
	url := srv.ClientURL()
	nc, err := nats.Connect(url)
	require.NoError(t, err)
	js, err := jetstream.New(nc)
	require.NoError(t, err)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_, err = js.CreateStream(ctx, jetstream.StreamConfig{Name: "HUB", Subjects: []string{"hub.evidence.>"}})
	require.NoError(t, err)
	nc.Close()

	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	require.NoError(t, pub.Publish("hub.evidence.run", []byte(`{"run_id":"run","n":1}`)))

	srv.Shutdown()
	srv.WaitForShutdown()
	require.Eventually(t, func() bool { return pub.nc.Status() != nats.CONNECTED }, 5*time.Second, 10*time.Millisecond)
	opts.Port = port
	restarted := natsserver.RunServer(&opts)
	t.Cleanup(restarted.Shutdown)
	require.Eventually(t, func() bool { return pub.nc.Status() == nats.CONNECTED }, 10*time.Second, 50*time.Millisecond)

	require.NoError(t, pub.Publish("hub.evidence.run", []byte(`{"run_id":"run","n":2}`)))
}

// Close removes the inbox subscription.
func TestCloseRemovesTheInboxSubscription(t *testing.T) {
	srv := startHub(t)
	pub, err := NewNATSPublisher(NATSConfig{URL: srv.ClientURL(), Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	acks := pub.acks
	require.True(t, acks.IsValid())

	require.NoError(t, pub.Close())

	assert.False(t, acks.IsValid())
}

// Publish calls from two goroutines are serialised: one inbox subscription
// serves every publish, and a waiting publish skips messages that are not its
// own reply, so two publishes at once could each skip the other's
// acknowledgement. The responder holds each request briefly and records whether
// a second one arrived while the first was unanswered.
func TestConcurrentPublishesAreSerialised(t *testing.T) {
	srv := startHub(t)
	url := srv.ClientURL()
	hub, err := nats.Connect(url)
	require.NoError(t, err)
	t.Cleanup(hub.Close)
	var pending, overlapped atomic.Int32
	_, err = hub.Subscribe("hub.relay.>", func(m *nats.Msg) {
		if pending.Add(1) > 1 {
			overlapped.Add(1)
		}
		go func() {
			time.Sleep(100 * time.Millisecond)
			pending.Add(-1)
			_ = m.Respond([]byte(`{"stream":"HUB","domain":"nova-hub","seq":1}`))
		}()
	})
	require.NoError(t, err)
	require.NoError(t, hub.Flush())
	pub, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "HUB", Domain: "nova-hub"})
	require.NoError(t, err)
	t.Cleanup(func() { _ = pub.Close() })
	pub.timeout = 2 * time.Second

	start := make(chan struct{})
	errs := make(chan error, 2)
	for i := 0; i < 2; i++ {
		go func(i int) {
			<-start
			errs <- pub.Publish("hub.relay.run", []byte(fmt.Sprintf(`{"run_id":"run","n":%d}`, i)))
		}(i)
	}
	close(start)
	for i := 0; i < 2; i++ {
		assert.NoError(t, <-errs)
	}
	assert.Zero(t, overlapped.Load(), "a second publish was sent while the first waited for its acknowledgement")
}
