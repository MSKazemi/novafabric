package forwarder

import (
	"context"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

// DefaultHubDomain is the JetStream domain the hub reference config
// (deploy/hpc/cluster-hub.conf.tmpl) declares. The server puts its domain in
// every publish acknowledgement, which is how the forwarder tells the hub's
// acknowledgement from one given by a JetStream on the compute node.
const DefaultHubDomain = "nova-hub"

// ErrNotFromHub reports a publish acknowledgement that did not come from the
// configured stream in the configured domain. The event stays in the spool.
var ErrNotFromHub = errors.New("forwarder: acknowledgement is not from the destination stream")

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
	// CreateStream creates or updates Stream on the connected server. It is for a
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
// Edge-keyless: this publisher holds no NovaSeal keystore.
type NATSPublisher struct {
	nc     *nats.Conn
	js     jetstream.JetStream
	stream string
	domain string
}

// NewNATSPublisher connects to cfg.URL and, only when cfg.CreateStream is set,
// ensures a JetStream stream named cfg.Stream covering "<SubjectPrefix>.>".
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
		if _, err := js.CreateOrUpdateStream(ctx, jetstream.StreamConfig{
			Name:     cfg.Stream,
			Subjects: []string{cfg.SubjectPrefix + ".>"},
		}); err != nil {
			nc.Close()
			return nil, fmt.Errorf("forwarder: ensure stream %q: %w", cfg.Stream, err)
		}
	}
	return &NATSPublisher{nc: nc, js: js, stream: cfg.Stream, domain: cfg.Domain}, nil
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
func (p *NATSPublisher) Publish(subject string, eventJSON []byte) error {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	digest := sha256.Sum256(eventJSON)
	ack, err := p.js.Publish(ctx, subject, eventJSON,
		jetstream.WithMsgID(hex.EncodeToString(digest[:])),
		jetstream.WithExpectStream(p.stream))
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

// Close drains and closes the NATS connection.
func (p *NATSPublisher) Close() error {
	p.nc.Close()
	return nil
}
