package forwarder

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

// DefaultHubDomain is the JetStream domain the hub reference config
// (deploy/hpc/cluster-hub.conf.tmpl) declares. The server puts its domain in
// every publish acknowledgement, which is how the forwarder tells the hub's
// acknowledgement from one given by a JetStream on the compute node.
const DefaultHubDomain = "nova-hub"

// ErrNotFromHub reports a publish acknowledgement that did not come from the
// configured stream in the configured domain. The event stays in the spool.
var ErrNotFromHub = errors.New("forwarder: acknowledgement is not from the destination stream")

// ErrStreamDropsEvents reports a destination stream that can acknowledge an
// event and then not keep it, so its acknowledgement must not empty a spool.
var ErrStreamDropsEvents = errors.New("forwarder: stream does not keep what it acknowledges")

// NATSConfig says where the events go and whose acknowledgement counts.
type NATSConfig struct {
	// URL is the NATS server to connect to: on a compute node, the local leaf node.
	URL string
	// Stream is the JetStream stream whose acknowledgement counts.
	Stream string
	// SubjectPrefix is used only with CreateStream, as "<SubjectPrefix>.>".
	SubjectPrefix string
	// Domain is the JetStream domain an acknowledgement must name; empty skips
	// the check, which is safe only when URL is the server that holds Stream.
	Domain string
	// CreateStream creates Stream on the connected server, or adds the subject to an
	// existing Stream without changing its other settings. It is for a
	// single NATS server that is itself the destination. On a leaf node it would
	// make the node acknowledge events the hub never received.
	CreateStream bool
	// CAFile is a PEM file the server's certificate is verified against instead
	// of the system's CA certificates. It applies to a tls:// URL.
	CAFile string
}

// NATSPublisher publishes events and waits for the destination stream to
// acknowledge each one. On a compute node the publish goes through the local
// leaf node to the hub's stream; the forwarder creates nothing on the node, so
// an unreachable hub is a publish error and the event stays in the spool.
//
// Each publish waits for its acknowledgement on a reply subject of its own,
// "<inbox>.<token>" with a fresh 128-bit token from crypto/rand, and counts only
// a message on exactly that subject. The connection subscribes once, to
// "<inbox>.*", and the server tells other clients (and, through the hub, other
// leaf nodes) only that wildcard, never a token. The nats.go request path is
// not used: its per-request token comes from math/rand, and a subscription per
// publish would announce the whole reply subject before the publish is sent.
//
// Publish calls are serialised: the one inbox subscription serves every
// publish, and a waiting publish skips what is not its own reply, so two at
// once could each skip the other's acknowledgement.
//
// Edge-keyless: this publisher holds no NovaSeal keystore.
type NATSPublisher struct {
	mu      sync.Mutex // held for a whole Publish
	nc      *nats.Conn
	acks    *nats.Subscription
	inbox   string
	stream  string
	domain  string
	timeout time.Duration
}

const (
	// replyTokenBytes is the size of the random part of each reply subject.
	replyTokenBytes = 16
	// publishTimeout bounds one Publish, retries included.
	publishTimeout = 5 * time.Second
	// The inbox holds at most this many unread messages, or bytes. Past either,
	// nats.go drops what arrives: a dropped acknowledgement is a publish that
	// times out, and the event stays in the spool.
	inboxPendingMsgs  = 4096
	inboxPendingBytes = 4 << 20
)

// NewNATSPublisher connects to cfg.URL and, only when cfg.CreateStream is set,
// ensures a JetStream stream named cfg.Stream covering "<SubjectPrefix>.>"
// (see ensureStream: an existing stream keeps its limits).
func NewNATSPublisher(cfg NATSConfig) (*NATSPublisher, error) {
	opts := []nats.Option{nats.Name("novafabric-spool-forwarder")}
	if cfg.CAFile != "" {
		opts = append(opts, nats.RootCAs(cfg.CAFile))
	}
	nc, err := nats.Connect(cfg.URL, opts...)
	if err != nil {
		return nil, connectError(cfg.URL, err)
	}
	js, err := jetstream.New(nc)
	if err != nil {
		nc.Close()
		return nil, fmt.Errorf("forwarder: jetstream init: %w", err)
	}
	if cfg.CreateStream {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if err := ensureStream(ctx, js, cfg.Stream, cfg.SubjectPrefix+".>"); err != nil {
			nc.Close()
			return nil, fmt.Errorf("forwarder: ensure stream %q: %w", cfg.Stream, err)
		}
	}
	inbox := nc.NewInbox()
	acks, err := nc.SubscribeSync(inbox + ".*")
	if err == nil {
		err = acks.SetPendingLimits(inboxPendingMsgs, inboxPendingBytes)
	}
	if err != nil {
		nc.Close()
		return nil, fmt.Errorf("forwarder: subscribe to the reply inbox: %w", err)
	}
	return &NATSPublisher{nc: nc, acks: acks, inbox: inbox, stream: cfg.Stream, domain: cfg.Domain,
		timeout: publishTimeout}, nil
}

// ensureStream makes the stream named name cover subject without resetting it.
// A missing stream is created with that one subject. An existing stream keeps
// every setting an operator gave it (limits, retention, replicas): when none of
// its subjects covers subject, subject is appended and nothing else changes. One
// that does not keep what it acknowledges is refused (see checkKeeps), unchanged.
// CreateOrUpdateStream would replace the whole config, so every forwarder start
// would set the operator's limits back to their defaults.
func ensureStream(ctx context.Context, js jetstream.JetStream, name, subject string) error {
	stream, err := js.Stream(ctx, name)
	if errors.Is(err, jetstream.ErrStreamNotFound) {
		_, err = js.CreateStream(ctx, jetstream.StreamConfig{Name: name, Subjects: []string{subject}})
		if !errors.Is(err, jetstream.ErrStreamNameAlreadyInUse) {
			return err
		}
		// Another forwarder created it in the meantime: treat it as existing.
		stream, err = js.Stream(ctx, name)
	}
	if err != nil {
		return err
	}
	info, err := stream.Info(ctx)
	if err != nil {
		return err
	}
	cfg := info.Config
	if err := checkKeeps(cfg); err != nil {
		return err
	}
	for _, filter := range cfg.Subjects {
		if subjectCovers(filter, subject) {
			return nil
		}
	}
	existing := strings.Join(cfg.Subjects, ", ")
	cfg.Subjects = append(cfg.Subjects, subject)
	if _, err := js.UpdateStream(ctx, cfg); err != nil {
		return fmt.Errorf("add subject %q to stream %q (subjects: %s); widen the stream's "+
			"subjects to cover it or change --subject-prefix: %w", subject, name, existing, err)
	}
	return nil
}

// checkKeeps refuses a stream configuration under which the server acknowledges
// an event and then does not keep it: the forwarder would delete the event from
// its spool. It is checked when the forwarder starts, not on every publish. Age,
// count and size limits are the operator's retention policy and are not refused.
func checkKeeps(cfg jetstream.StreamConfig) error {
	var reason string
	switch {
	case cfg.Retention == jetstream.InterestPolicy:
		reason = "interest retention stores nothing while no consumer is interested"
	case cfg.MaxMsgsPerSubject > 0:
		reason = fmt.Sprintf("its limit of %d message(s) per subject drops a run's older events",
			cfg.MaxMsgsPerSubject)
	case cfg.Storage == jetstream.MemoryStorage:
		reason = "memory storage is lost when the server stops"
	default:
		return nil
	}
	return fmt.Errorf("%w: %s; use file storage, limits retention and no per-subject limit",
		ErrStreamDropsEvents, reason)
}

// subjectCovers reports whether filter matches every subject that subject
// matches (NATS wildcards: `*` one token, `>` one or more trailing tokens).
func subjectCovers(filter, subject string) bool {
	f := strings.Split(filter, ".")
	s := strings.Split(subject, ".")
	for i, ft := range f {
		if ft == ">" {
			return i < len(s)
		}
		if i >= len(s) || s[i] == ">" {
			return false
		}
		if ft != "*" && ft != s[i] {
			return false
		}
	}
	return len(f) == len(s)
}

// connectError reports a failed connect without the URL's credentials. nats.go
// and net/url quote the URL, or pieces of it cut at characters a password may
// hold, so when the URL has a credential none of their text is repeated: only a
// reason from the fixed list below. No %w, which would carry the text along.
func connectError(rawURL string, err error) error {
	if !strings.Contains(rawURL, "@") {
		return fmt.Errorf("forwarder: nats connect %q: %s", rawURL, err.Error())
	}
	reason := "the error text is withheld because it can quote the URL"
	var unknownAuthority x509.UnknownAuthorityError
	var hostname x509.HostnameError
	switch {
	case errors.Is(err, nats.ErrAuthorization):
		reason = "authorization violation: check the user and password (error text withheld)"
	case errors.Is(err, nats.ErrSecureConnWanted):
		reason = "the server offers no TLS (error text withheld)"
	case errors.As(err, &unknownAuthority), errors.As(err, &hostname):
		reason = "the server's certificate does not verify: check --nats-ca (error text withheld)"
	case errors.Is(err, nats.ErrNoServers):
		reason = "no server is reachable (error text withheld)"
	}
	return fmt.Errorf("forwarder: nats connect %q: %s", RedactURL(rawURL), reason)
}

// Publish sends one event to subject and returns nil only when the destination
// stream (and domain, when set) has acknowledged it. What that acknowledgement
// is worth is the destination's configuration: with file storage and
// sync_interval "always", as in the hub reference config, the event has been
// written and flushed to that server's disk.
//
// Delivery is at least once. The message id is the digest of the bytes, so a
// re-publish of the same event (a lost ACK, a restart before the spool
// checkpoint advanced) is stored once within the stream's duplicate window
// (JetStream default: 2 minutes), and two events that differ are never
// collapsed, even if they share an event_id. A redelivery after the window is
// stored again; a reader tells the copies apart by event_id.
//
// An event over the server's or the stream's size limit fails with an error that wraps
// [spool.ErrEventRefused]: no later attempt can succeed while the limit stands.
func (p *NATSPublisher) Publish(subject string, eventJSON []byte) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), p.timeout)
	defer cancel()
	digest := sha256.Sum256(eventJSON)
	msg := nats.NewMsg(subject)
	msg.Data = eventJSON
	msg.Header.Set(jetstream.MsgIDHeader, hex.EncodeToString(digest[:]))
	msg.Header.Set(jetstream.ExpectedStreamHeader, p.stream)
	ack, err := p.publish(ctx, msg)
	if tooLargeForDestination(err) {
		return fmt.Errorf("%w: publish %q: over a size limit (the server's max_payload or stream %q's "+
			"max_msg_size): %w", spool.ErrEventRefused, subject, p.stream, err)
	}
	if err != nil {
		return fmt.Errorf("forwarder: jetstream publish %q: %w (no acknowledgement from stream %q: "+
			"is the destination reachable, does the stream exist and have room, and is the subject allowed?)",
			subject, err, p.stream)
	}
	if ack.Stream != p.stream {
		return fmt.Errorf("%w: stream %q answered, want %q", ErrNotFromHub, ack.Stream, p.stream)
	}
	if p.domain != "" && ack.Domain != p.domain {
		return fmt.Errorf("%w: JetStream domain %q answered, want %q (a stream on the node itself, "+
			"or a destination without that domain: see --hub-domain)", ErrNotFromHub, ack.Domain, p.domain)
	}
	return nil
}

// tooLargeForDestination reports whether err says the event is over the limit of
// the connected server (checked by nats.go before it sends) or of the stream.
func tooLargeForDestination(err error) bool {
	var api *jetstream.APIError
	return errors.Is(err, nats.ErrMaxPayload) ||
		errors.As(err, &api) && api.ErrorCode == jetstream.JSErrCodeStreamMessageExceedsMaximum
}

// publish sends msg and returns the acknowledgement that arrives on the reply
// subject of this send. A "no responders" answer is retried as jetstream.Publish
// does (a stream leader may be changing), each time with a new reply subject.
func (p *NATSPublisher) publish(ctx context.Context, msg *nats.Msg) (*jetstream.PubAck, error) {
	for attempt := 0; ; attempt++ {
		reply, err := p.newReplySubject()
		if err != nil {
			return nil, err
		}
		msg.Reply = reply
		if err := p.nc.PublishMsg(msg); err != nil {
			return nil, err
		}
		resp, err := p.awaitReply(ctx, reply)
		if err != nil {
			return nil, err
		}
		if len(resp.Data) > 0 || resp.Header.Get("Status") != "503" {
			return decodePubAck(resp.Data)
		}
		if attempt >= jetstream.DefaultPubRetryAttempts {
			return nil, jetstream.ErrNoStreamResponse
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(jetstream.DefaultPubRetryWait):
		}
	}
}

// newReplySubject is "<inbox>.<32 hex digits from crypto/rand>". If crypto/rand
// fails, so does the publish: there is no weaker fallback.
func (p *NATSPublisher) newReplySubject() (string, error) {
	var token [replyTokenBytes]byte
	if _, err := rand.Read(token[:]); err != nil {
		return "", fmt.Errorf("forwarder: reply token: %w", err)
	}
	return p.inbox + "." + hex.EncodeToString(token[:]), nil
}

// awaitReply returns the first message on reply. Any other message on the
// inbox is skipped: a late answer to an earlier send, or one that another
// client addressed to this inbox. Messages the inbox dropped for being over its
// limits do not end the wait; the deadline does.
func (p *NATSPublisher) awaitReply(ctx context.Context, reply string) (*nats.Msg, error) {
	for {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		m, err := p.acks.NextMsgWithContext(ctx)
		if errors.Is(err, nats.ErrSlowConsumer) {
			continue
		}
		if err != nil {
			return nil, err
		}
		if m.Subject == reply {
			return m, nil
		}
	}
}

// decodePubAck reads a JetStream publish acknowledgement, or the error the
// server answered with instead.
func decodePubAck(data []byte) (*jetstream.PubAck, error) {
	var resp struct {
		Error *jetstream.APIError `json:"error,omitempty"`
		*jetstream.PubAck
	}
	if err := json.Unmarshal(data, &resp); err != nil {
		return nil, jetstream.ErrInvalidJSAck
	}
	if resp.Error != nil {
		return nil, fmt.Errorf("nats: %w", resp.Error)
	}
	if resp.PubAck == nil || resp.Stream == "" {
		return nil, jetstream.ErrInvalidJSAck
	}
	return resp.PubAck, nil
}

// Close removes the inbox subscription and closes the NATS connection.
func (p *NATSPublisher) Close() error {
	_ = p.acks.Unsubscribe()
	p.nc.Close()
	return nil
}
