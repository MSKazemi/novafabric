// Command novafabric-spool-forwarder is the resident spool-drain (ADR-0092
// slice C, C0.3c). It drains the local event spool and publishes each
// EventEnvelope v1 record to a NATS JetStream stream. It holds no NovaSeal
// keystore (OQ-C-1 hub-sign): the envelopes it publishes are unsigned, and the
// hub that would sign them (novafabric-hpc-hub) is not implemented yet.
// Maturity: experimental.
//
// The server must be a tls:// URL: any user of a compute node can listen on the
// leaf node's port while the leaf is down, so the leaf proves who it is before it
// is sent the password or an event.
//
// One forwarder drains a spool directory at a time (see lockSpool).
//
// The checkpoint advances only after the destination stream has acknowledged the
// event. By default that stream is the HPC hub's, reached through the node's leaf
// node, and the forwarder creates nothing; --create-stream is for a single NATS
// server that is itself the destination.
//
// A drain error is fatal: the process exits non-zero and re-reads the in-flight
// batch from the persisted spool checkpoint when it is restarted. Run it under a
// supervisor that restarts it; NovaFabric ships none.
//
// Usage:
//
//	novafabric-spool-forwarder --spool /var/spool/novafabric --nats-ca /etc/nats/tls/local.crt
//
// Run with -h for every flag, environment variable and exit code, or see
// docs/collector-reference.md.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/MSKazemi/novafabric/collector/internal/forwarder"
	"github.com/MSKazemi/novafabric/collector/internal/hpc"
	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

func envOr(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

// usageText is printed by -h/--help and on a flag error.
const usageText = `novafabric-spool-forwarder: drain the local NovaFabric event spool into NATS JetStream.

Maturity: experimental. It publishes UNSIGNED EventEnvelope v1 records and holds no
signing key; signing at the hub is not implemented yet (novafabric-hpc-hub is a stub).

Usage:
  novafabric-spool-forwarder --spool DIR [--nats URL] [--stream NAME] [--subject-prefix P]
                             [--nats-ca FILE] [--hub-domain D] [--create-stream]
                             [--interval D] [--max-events N]
                             [--drain-until-empty [--max-passes N] [--drain-timeout D]
                             [--max-drain-bytes N]]
                             [--run-as UID:GID[,GID...]]

Each pass reads up to --max-events committed events, publishes each one to
<subject-prefix>.<run_id> and waits for --stream to acknowledge it. About once a second
and at the end of the pass it advances the spool checkpoint (DIR/checkpoint.json) and
deletes the segment files it has fully forwarded. It runs until SIGINT or SIGTERM. Delivery is at least once.

One forwarder drains a spool directory at a time: it holds a lock on DIR/forwarder.lock,
or on DIR alone if the disk has no room for that file, and a second one
exits 4. Where the filesystem has no flock it warns and runs unlocked.

An event over the server's or the stream's size limit can never be sent. It is kept as
DIR/refused-<digest>.unreadable with a warning, and the events behind it are sent.

The server must be a tls:// URL, verified against --nats-ca or else the system's CA
certificates. Put a password in NOVA_NATS_URL: every user of the node can read a
command line, so --nats refuses one. To drain a spool that belongs to another user, root
starts the forwarder with --run-as: it then handles the files as that user, who cannot read
the password. That user must be able to read the --nats-ca file.

By default the stream is the hub's: the forwarder creates nothing, and accepts an
acknowledgement only from --stream in the JetStream domain --hub-domain. For a single
NATS server that is itself the destination, use --create-stream. It then refuses to
start on a stream with interest retention, a per-subject limit or memory storage.

Flags:
`

// usageFooter follows the flag list in the help output.
const usageFooter = `
Environment (a flag given on the command line wins):
  NOVAFABRIC_SPOOL_DIR      default for --spool
  NOVA_NATS_URL             default for --nats
  NOVAFABRIC_SPOOL_NATS_CA  default for --nats-ca
  NOVAFABRIC_SPOOL_STREAM   default for --stream
  NOVAFABRIC_SPOOL_SUBJECT  default for --subject-prefix
  NOVAFABRIC_SPOOL_HUB_DOMAIN     default for --hub-domain
  NOVAFABRIC_SPOOL_CREATE_STREAM  "1" or "true" is the default for --create-stream
  NOVA_DLQ_DIR              creates that dead-letter directory at start; nothing is written
                            to it here, since only a spool write routes an event there

Exit codes:
  3  --drain-until-empty only: events are left unsent, because a pass, time or
     byte limit stopped the drain, or the spool holds *.unreadable files (unreadable segments,
     events refused for their size) or an event whose writer
     was killed before committing it (*.jsonl.staged); they stay in the spool
  4  another forwarder is draining the spool; nothing was sent
  0  stopped cleanly on SIGINT/SIGTERM (also for -h)
  1  the spool could not be opened, NATS was unreachable, the stream could not be
     created or was refused (--create-stream), a spool read failed, or an event was not
     acknowledged by the stream. The in-flight batch stays in the spool; a restart re-reads it, so
     run this under a supervisor that restarts it
  2  usage error: no spool directory, a zero or negative --interval or --max-events,
     a server URL that is not tls://, a password in --nats, or an unknown flag

See docs/collector-reference.md.
`

// Default JetStream names. The Python consumers (nova collector rebuild,
// NATSJetStreamConsumer) default to the same values, kept in
// src/novafabric/evidence_fabric/_nats_names.py; a test there fails if the two
// sides drift apart.
const (
	defaultEvidenceStream        = "NOVA_EVIDENCE"
	defaultEvidenceSubjectPrefix = "nova.evidence"
)

// spoolSizeBound is the size bound passed when the forwarder opens the spool.
// The bound is enforced only when an event is written (spool.Write), and the
// forwarder only reads and commits, so the value never limits anything here. It
// keeps the 1 GiB the removed --max-bytes flag defaulted to; that flag only fed
// this argument and was removed before any collector binary was released.
const spoolSizeBound int64 = 1 << 30

// options holds the parsed command line.
type options struct {
	spoolDir  string
	natsURL   string
	stream    string
	prefix    string
	interval  time.Duration
	maxEvents int

	drainUntilEmpty bool
	maxPasses       int
	drainTimeout    time.Duration
	maxDrainBytes   int64

	createStream bool
	hubDomain    string
	natsCA       string
	runAs        string
}

// defineFlags registers every flag on fs and returns where their values land
// after fs.Parse. Defaults come from the environment where one is documented.
func defineFlags(fs *flag.FlagSet) *options {
	o := &options{}
	fs.StringVar(&o.spoolDir, "spool", os.Getenv("NOVAFABRIC_SPOOL_DIR"),
		"Spool directory to drain (required; env NOVAFABRIC_SPOOL_DIR). Created if missing")
	fs.StringVar(&o.natsURL, "nats", envOr("NOVA_NATS_URL", "tls://127.0.0.1:4222"),
		"NATS server URL, tls:// only; no password here (env NOVA_NATS_URL)")
	// The help, which a usage error prints too, shows defaults: not a password.
	fs.Lookup("nats").DefValue = forwarder.RedactURL(o.natsURL)
	fs.StringVar(&o.stream, "stream", envOr("NOVAFABRIC_SPOOL_STREAM", defaultEvidenceStream),
		"JetStream stream that must acknowledge each event (env NOVAFABRIC_SPOOL_STREAM)")
	fs.StringVar(&o.prefix, "subject-prefix", envOr("NOVAFABRIC_SPOOL_SUBJECT", defaultEvidenceSubjectPrefix),
		"JetStream subject prefix; each event goes to <prefix>.<run_id>, or <prefix>.unknown without a run_id (env NOVAFABRIC_SPOOL_SUBJECT)")
	fs.DurationVar(&o.interval, "interval", 500*time.Millisecond, "Pause between drain passes (Go duration, e.g. 500ms, 2s)")
	fs.IntVar(&o.maxEvents, "max-events", 1000, "Max events read and published per drain pass")
	fs.BoolVar(&o.drainUntilEmpty, "drain-until-empty", false,
		"Job-end mode: drain passes until the spool is empty, then exit 0. Stops early at --max-passes or "+
			"--drain-timeout, keeps what is left (exit 3), and never deletes the spool. Does not run as a resident process")
	fs.IntVar(&o.maxPasses, "max-passes", 100, "Job-end mode only: most drain passes")
	fs.DurationVar(&o.drainTimeout, "drain-timeout", 60*time.Second,
		"Job-end mode only: wall-clock limit for the whole drain (Go duration, e.g. 45s); checked between passes")
	fs.Int64Var(&o.maxDrainBytes, "max-drain-bytes", 0,
		"Job-end mode only: stop before the event that would take what this drain sent over this many bytes; "+
			"at least one event is sent. 0 means no limit")
	createStream, _ := strconv.ParseBool(os.Getenv("NOVAFABRIC_SPOOL_CREATE_STREAM"))
	fs.BoolVar(&o.createStream, "create-stream", createStream,
		"Create --stream on the --nats server, or add <subject-prefix>.> to an existing one (its limits are kept; change them with `nats stream edit`). Only for a single server "+
			"that is the destination, never a leaf node (env NOVAFABRIC_SPOOL_CREATE_STREAM)")
	hubDomain, set := os.LookupEnv("NOVAFABRIC_SPOOL_HUB_DOMAIN")
	if !set {
		hubDomain = forwarder.DefaultHubDomain
	}
	fs.StringVar(&o.hubDomain, "hub-domain", hubDomain,
		"JetStream domain an acknowledgement must name; empty skips the check. Without this flag or its "+
			"variable, --create-stream skips it (env NOVAFABRIC_SPOOL_HUB_DOMAIN)")
	fs.StringVar(&o.natsCA, "nats-ca", os.Getenv("NOVAFABRIC_SPOOL_NATS_CA"),
		"PEM file the server's certificate is verified against, instead of the system's CA "+
			"certificates (env NOVAFABRIC_SPOOL_NATS_CA)")
	fs.StringVar(&o.runAs, "run-as", "",
		"Started by root: become this user, as UID:GID[,GID...], before the spool is touched. The user's other "+
			"processes cannot read the NATS password from the forwarder (Linux only)")
	return o
}

// checkServer refuses a server the forwarder cannot authenticate, and a
// password given where every user of the node can read it. Its errors do not
// repeat the URL.
func checkServer(o *options, fs *flag.FlagSet) error {
	for _, server := range strings.Split(o.natsURL, ",") {
		rest, ok := strings.CutPrefix(strings.TrimSpace(server), "tls://")
		if !ok {
			return errors.New("the NATS server URL (--nats, NOVA_NATS_URL) must start with tls://: " +
				"without TLS the server cannot be told from another user's on the same port")
		}
		// Unencoded, these end the host part early: the start of the password
		// would be read as a host name and looked up in DNS.
		if end := strings.IndexAny(rest, "/?#"); end >= 0 && strings.LastIndexByte(rest, '@') > end {
			return errors.New("percent-encode '/', '?' and '#' in the NATS URL's user, password or token")
		}
	}
	onCommandLine := false
	fs.Visit(func(f *flag.Flag) { onCommandLine = onCommandLine || f.Name == "nats" })
	if onCommandLine && strings.Contains(o.natsURL, "@") {
		return errors.New("--nats holds a credential, which every user of this node can read; " +
			"set NOVA_NATS_URL instead")
	}
	return nil
}

// ackDomain is the domain the publisher requires. With --create-stream the
// connected server is the destination, so the hub's default domain is not
// expected of it; a domain the operator named still is.
func ackDomain(o *options, fs *flag.FlagSet) string {
	if !o.createStream {
		return o.hubDomain
	}
	_, named := os.LookupEnv("NOVAFABRIC_SPOOL_HUB_DOMAIN")
	fs.Visit(func(f *flag.Flag) { named = named || f.Name == "hub-domain" })
	if named {
		return o.hubDomain
	}
	return ""
}

// newFlagSet returns the command's flag set, every flag registered and the
// usage text set. ExitOnError: -h exits 0, a flag error exits 2.
func newFlagSet() (*flag.FlagSet, *options) {
	fs := flag.NewFlagSet("novafabric-spool-forwarder", flag.ExitOnError)
	opts := defineFlags(fs)
	fs.Usage = func() { usage(fs) }
	return fs, opts
}

func usage(fs *flag.FlagSet) {
	out := fs.Output()
	_, _ = fmt.Fprint(out, usageText)
	fs.PrintDefaults()
	_, _ = fmt.Fprint(out, usageFooter)
}

func main() {
	os.Exit(run(os.Args[1:], os.Stderr))
}

// run is main without the process exit, so tests can reach every early return.
// -h and a flag error still exit inside Parse.
func run(args []string, stderr io.Writer) int {
	fs, opts := newFlagSet()
	fs.SetOutput(stderr)
	_ = fs.Parse(args) // ExitOnError: Parse exits on -h or a bad flag

	if opts.spoolDir == "" {
		slog.Error("spool directory required (--spool or NOVAFABRIC_SPOOL_DIR)")
		return exitUsage
	}
	// Refuse impossible drain options before touching the spool or NATS: they
	// are a usage error, not a drain failure a restart could cure.
	if err := checkOptions(opts, fs); err != nil {
		return exitUsage
	}
	if err := checkServer(opts, fs); err != nil {
		slog.Error("invalid options", "error", err)
		return exitUsage
	}

	if opts.runAs != "" {
		id, err := parseRunAs(opts.runAs)
		if err != nil {
			slog.Error("invalid options", "error", err)
			return exitUsage
		}
		if err := become(id); err != nil {
			slog.Error("not started; the spool is unchanged", "error", err)
			return exitFailure
		}
		// The failed connection would not say this: its error text is withheld.
		if opts.natsCA != "" {
			ca, err := os.Open(opts.natsCA)
			if err != nil {
				slog.Error("not started; the user of --run-as cannot read --nats-ca", "error", err)
				return exitFailure
			}
			_ = ca.Close()
		}
	}

	unlock, err := lockSpool(opts.spoolDir)
	if errors.Is(err, errSpoolLocked) {
		slog.Error("the spool is already being drained; nothing was sent and the spool is unchanged",
			"spool", opts.spoolDir, "error", err)
		return exitLocked
	}
	if err != nil {
		slog.Error("open spool", "error", err)
		return exitFailure
	}
	defer unlock()

	store, err := hpc.NewSpoolStore(opts.spoolDir, spoolSizeBound, nil, spool.WithMaxFiles(opts.maxFiles()))
	if err != nil {
		slog.Error("open spool", "error", err)
		return exitFailure
	}
	defer func() { _ = store.Close() }()

	domain := ackDomain(opts, fs)
	pub, err := forwarder.NewNATSPublisher(forwarder.NATSConfig{
		URL:           opts.natsURL,
		Stream:        opts.stream,
		SubjectPrefix: opts.prefix,
		Domain:        domain,
		CreateStream:  opts.createStream,
		CAFile:        opts.natsCA,
	})
	if err != nil {
		slog.Error("connect NATS JetStream", "error", err)
		return exitFailure
	}
	defer func() { _ = pub.Close() }()

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	if opts.drainUntilEmpty {
		return runJobEndDrain(ctx, opts, store, pub)
	}

	slog.Info("novafabric-spool-forwarder: draining",
		"spool", opts.spoolDir, "nats", forwarder.RedactURL(opts.natsURL), "stream", opts.stream,
		"subject_prefix", opts.prefix, "hub_domain", domain, "create_stream", opts.createStream)
	if err := forwarder.New(store, pub, opts.prefix).Run(ctx, opts.interval, opts.maxEvents); err != nil {
		code := exitCodeForRunError(err)
		if code == exitUsage {
			slog.Error("invalid options", "error", err)
		} else {
			slog.Error("forwarder exited with error (restart to re-read the in-flight batch)", "error", err)
		}
		return code
	}
	slog.Info("novafabric-spool-forwarder: stopped cleanly")
	return 0
}

// runJobEndDrain is the --drain-until-empty mode: one bounded drain, then exit.
// The time limit is --drain-timeout counted from here, under the signal context.
// Exit 0 means the spool was found empty and holds no set-aside segment and no
// complete event its writer did not commit; exit 3
// means events are left unsent, and they stay in the spool; exit 1 is a failure.
func runJobEndDrain(ctx context.Context, opts *options, store *hpc.SpoolStore, pub forwarder.Publisher) int {
	dctx, cancel := context.WithTimeout(ctx, opts.drainTimeout)
	defer cancel()
	fwd := forwarder.New(store, pub, opts.prefix)
	fwd.MaxDrainBytes = opts.maxDrainBytes
	forwarded, drained, err := fwd.DrainUntilEmpty(dctx, opts.maxEvents, opts.maxPasses)
	if err != nil {
		slog.Error("job-end drain failed; the spool is kept", "error", err, "forwarded", forwarded)
		return exitCodeForRunError(err)
	}
	setAside, err := spool.SetAsideSegments(opts.spoolDir, opts.maxFiles())
	if err != nil {
		slog.Error("job-end drain: cannot list the spool; it is kept", "error", err, "forwarded", forwarded)
		return exitFailure
	}
	if drained && setAside > 0 {
		slog.Warn("job-end drain left unreadable segments or refused events that were not sent; the spool is kept",
			"forwarded", forwarded, "unreadable_segments", setAside)
		return exitIncomplete
	}
	uncommitted, err := spool.UncommittedEvents(opts.spoolDir, opts.maxFiles())
	if err != nil {
		slog.Error("job-end drain: cannot list the spool; it is kept", "error", err, "forwarded", forwarded)
		return exitFailure
	}
	if drained && uncommitted > 0 {
		slog.Warn("job-end drain left events a killed writer had not committed; the spool is kept, "+
			"and a drain started 5 minutes after they were written sends them",
			"forwarded", forwarded, "uncommitted_events", uncommitted)
		return exitIncomplete
	}
	if !drained {
		slog.Warn("job-end drain stopped before the spool was empty; the spool is kept",
			"forwarded", forwarded, "max_passes", opts.maxPasses, "drain_timeout", opts.drainTimeout,
			"max_drain_bytes", opts.maxDrainBytes)
		return exitIncomplete
	}
	slog.Info("novafabric-spool-forwarder: spool drained", "forwarded", forwarded)
	return 0
}

// Exit codes beyond 0 (clean stop).
const (
	exitFailure    = 1 // drain, spool or NATS failure: a restart re-reads the batch
	exitUsage      = 2 // usage error: a restart cannot help
	exitIncomplete = 3 // --drain-until-empty left events unsent (a limit, unreadable or uncommitted segments); the spool is kept
	exitLocked     = 4 // another forwarder holds the spool's lock; nothing was sent
)

// checkOptions validates the drain options after flag parsing. On a bad value it
// writes "error: <reason>" and the usage text, flag list included, to the flag
// set's output and returns the error, which wraps forwarder.ErrInvalidOptions.
func checkOptions(o *options, fs *flag.FlagSet) error {
	if err := forwarder.ValidateOptions(o.interval, o.maxEvents); err != nil {
		_, _ = fmt.Fprintf(fs.Output(), "error: %v\n\n", err)
		usage(fs)
		return err
	}
	if o.drainUntilEmpty && (o.maxPasses <= 0 || o.drainTimeout <= 0 || o.maxDrainBytes < 0) {
		err := fmt.Errorf("%w: --max-passes and --drain-timeout must be positive, and --max-drain-bytes not negative",
			forwarder.ErrInvalidOptions)
		_, _ = fmt.Fprintf(fs.Output(), "error: %v\n\n", err)
		usage(fs)
		return err
	}
	return nil
}

// exitCodeForRunError maps an error from Forwarder.Run to the process exit
// code: invalid options are a usage error (2), not a drain failure (1) whose
// log line tells the operator a restart will re-read the batch.
func exitCodeForRunError(err error) int {
	if errors.Is(err, forwarder.ErrInvalidOptions) {
		return exitUsage
	}
	return exitFailure
}
