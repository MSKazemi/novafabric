// Package hpc manages the lifecycle of a NATS leaf node that runs on HPC
// compute nodes as part of the NovaFabric collector tier.
//
// Each Slurm job step or Kubernetes pod starts one Leaf, a relay to the hub.
// It keeps no JetStream store: an acknowledgement given on the node would tell
// the forwarder that an event is safe when the hub has never seen it. Events
// wait in the spool directory until the hub acknowledges them.
//
// The Leaf never uses privileged kernel primitives.  All persistence is via
// the spool package (os.Rename as the only atomic primitive).
package hpc

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"text/template"
	"time"
	"unicode"
)

// LeafConfig holds all parameters needed to start a NATS leaf node.
type LeafConfig struct {
	// SpoolDir is the directory where the spool stores segment files. The leaf
	// writes its config there.
	SpoolDir string

	// JobID identifies the Slurm or Kubernetes job that owns this leaf.
	JobID string

	// ClusterID identifies the NovaFabric cluster (matches Hub config).
	ClusterID string

	// NodeID identifies this compute node within the cluster.
	NodeID string

	// HubAddress is the hub's leaf node listener: host:port, or a tls:// or
	// nats:// URL without credentials.
	HubAddress string

	// TLSDir holds leaf.crt, leaf.key and ca.crt, which authenticate this leaf
	// to the hub, and local.crt and local.key, with which its local listener
	// proves itself to this node's forwarder. Defaults to /etc/nats/tls.
	TLSDir string
}

// LeafPasswordEnv names the variable that holds the password local clients give
// the leaf node. It stays out of the config file, which may be on a shared file
// system; nats-server reads it from the environment it inherits.
const LeafPasswordEnv = "NOVA_LEAF_PASSWORD"

// leafPassword is what LeafPasswordEnv may hold: long, and read by nats-server's
// config parser as a string whatever it is (a leading digit can make a number).
var leafPassword = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]{31,}$`)

// ErrLeafPassword reports a missing or weak leaf node password.
var ErrLeafPassword = errors.New("hpc leaf: " + LeafPasswordEnv +
	" must be set to at least 32 letters, digits, '-' or '_', starting with a letter")

// defaultTLSDir is where deploy/hpc puts a node's certificates.
const defaultTLSDir = "/etc/nats/tls"

// natsConfigTemplate is the NATS server configuration file template for a
// leaf node.  Fields are populated from LeafConfig.
//
// Local clients are served on loopback only (nats-server's default is every
// interface), over TLS and with a password: every user of the node can reach
// loopback, and listen on it while the leaf is down. The connection to the hub is
// TLS with a client certificate, which is how the hub identifies a leaf node.
// nats-server refuses to start when one of the files is missing.
const natsConfigTemplate = `# NovaFabric collector — NATS leaf node config
# Generated automatically; do not edit by hand.

server_name: "nova-leaf-{{.NodeID}}"

listen: "127.0.0.1:4222"

tls {
  cert_file: "{{.TLSDir}}/local.crt"
  key_file: "{{.TLSDir}}/local.key"
}

authorization {
  users: [ { user: "nova-forwarder", password: $NOVA_LEAF_PASSWORD } ]
}

leafnodes {
  remotes = [
    {
      url: "{{.HubAddress}}"
      tls {
        cert_file: "{{.TLSDir}}/leaf.crt"
        key_file: "{{.TLSDir}}/leaf.key"
        ca_file: "{{.TLSDir}}/ca.crt"
      }
    }
  ]
}
`

var parsedNATSTemplate = template.Must(template.New("nats-leaf").Parse(natsConfigTemplate))

// Leaf manages the lifecycle of a single NATS leaf node process on a compute
// node.
type Leaf struct {
	cfg  LeafConfig
	proc *exec.Cmd
	done chan struct{}
}

// ErrInvalidHubAddress reports a hub address the leaf cannot dial. The message
// does not repeat the address, which may hold a credential.
var ErrInvalidHubAddress = errors.New("hpc leaf: invalid hub address, want host:port or tls://host:port")

// errInvalidConfigValue reports a value that cannot stand in the NATS config.
var errInvalidConfigValue = errors.New("hpc leaf: invalid configuration value")

// nodeIDPattern is what a node ID may hold: the characters of a host name, and '_'.
var nodeIDPattern = regexp.MustCompile(`^[A-Za-z0-9._-]*$`)

// checkConfigValues refuses a value that would change the NATS config. The
// template puts each one between quotes, so a quote, a backslash or a line break
// in it could end the string and add settings, such as a second listener.
func checkConfigValues(cfg LeafConfig) error {
	if !nodeIDPattern.MatchString(cfg.NodeID) {
		return fmt.Errorf("%w: node ID %q may hold only letters, digits, '.', '_' and '-'",
			errInvalidConfigValue, cfg.NodeID)
	}
	if strings.ContainsFunc(cfg.TLSDir, func(r rune) bool { return r == '"' || r == '\\' || unicode.IsControl(r) }) {
		return fmt.Errorf("%w: TLS directory %q holds a quote, a backslash or a control character",
			errInvalidConfigValue, cfg.TLSDir)
	}
	return nil
}

// hubURL returns the URL the leaf dials for address. nats-server reads a bare
// "host:port" as a URL whose scheme is the host, and then dials ":7422".
func hubURL(address string) (string, error) {
	raw := address
	if !strings.Contains(raw, "://") {
		raw = "tls://" + raw
	}
	u, err := url.Parse(raw)
	if err != nil || (u.Scheme != "tls" && u.Scheme != "nats") || u.User != nil ||
		u.Hostname() == "" || u.Port() == "" || (u.Path != "" && u.Path != "/") || u.RawQuery != "" ||
		strings.ContainsAny(u.Host, "\"\\{} ") {
		return "", ErrInvalidHubAddress
	}
	return u.Scheme + "://" + u.Host, nil
}

// NewLeaf constructs a Leaf from cfg.  It does not start the NATS process;
// call Start for that.
func NewLeaf(cfg LeafConfig) *Leaf {
	if cfg.TLSDir == "" {
		cfg.TLSDir = defaultTLSDir
	}
	return &Leaf{cfg: cfg, done: make(chan struct{})}
}

// Start creates the spool directory, writes the NATS config file, and starts
// the NATS server as a child process.
//
// Start returns an error if the directory cannot be created, the config file
// cannot be written, or the NATS binary cannot be found or launched.
func (l *Leaf) Start(ctx context.Context) error {
	// Create spool directory hierarchy.
	if err := os.MkdirAll(l.cfg.SpoolDir, 0o750); err != nil {
		return fmt.Errorf("hpc leaf: create spool dir %s: %w", l.cfg.SpoolDir, err)
	}

	// Write NATS config file.
	cfgPath := filepath.Join(l.cfg.SpoolDir, "nats-leaf.conf")
	if err := l.writeNATSConfig(cfgPath); err != nil {
		return err
	}

	// Start nats-server subprocess.
	natsPath, err := exec.LookPath("nats-server")
	if err != nil {
		return fmt.Errorf("hpc leaf: nats-server not found in PATH: %w", err)
	}

	l.proc = exec.CommandContext(ctx, natsPath, "-c", cfgPath)
	l.proc.Stdout = os.Stdout
	l.proc.Stderr = os.Stderr

	if err := l.proc.Start(); err != nil {
		return fmt.Errorf("hpc leaf: start nats-server: %w", err)
	}

	slog.Info("hpc leaf: nats-server started",
		"pid", l.proc.Process.Pid,
		"config", cfgPath,
		"job_id", l.cfg.JobID,
		"node_id", l.cfg.NodeID)

	// Monitor process exit in the background.
	go func() {
		defer close(l.done)
		if waitErr := l.proc.Wait(); waitErr != nil {
			slog.Warn("hpc leaf: nats-server exited", "error", waitErr)
		}
	}()

	return nil
}

// Stop asks the NATS leaf node to shut down gracefully and kills it only if it does not exit
// within flushTimeout.
//
// nats-server writes its JetStream state to disk on SIGTERM, so a graceful stop is the flush.
// This used to run `nats stream purge` "to flush" — a delete-all command that destroys every
// message in a stream, would have erased un-forwarded evidence at job end had a stream name or
// -f ever been added, and without them only failed in a non-interactive epilog (review
// go-collector-ts-packages-10). No `nats` CLI command is run here.
//
// Stop always returns nil in compliance with FR-12 (the HPC spool agent must
// exit 0 regardless of flush outcome so that Slurm epilog scripts complete
// cleanly).
func (l *Leaf) Stop(_ context.Context, flushTimeout time.Duration) error {
	if l.proc == nil || l.proc.Process == nil {
		return nil
	}

	if termErr := l.proc.Process.Signal(syscall.SIGTERM); termErr != nil {
		slog.Warn("hpc leaf: SIGTERM nats-server (non-fatal)", "error", termErr)
	}

	select {
	case <-l.done:
	case <-time.After(flushTimeout):
		slog.Warn("hpc leaf: nats-server did not exit within the flush timeout; killing it",
			"timeout", flushTimeout)
		if killErr := l.proc.Process.Kill(); killErr != nil {
			slog.Warn("hpc leaf: kill nats-server (non-fatal)", "error", killErr)
		}
		// Wait for the goroutine monitoring proc.Wait to finish.
		select {
		case <-l.done:
		case <-time.After(5 * time.Second):
			slog.Warn("hpc leaf: timed out waiting for nats-server to exit")
		}
	}

	slog.Info("hpc leaf: stopped", "job_id", l.cfg.JobID, "node_id", l.cfg.NodeID)
	return nil // FR-12: always exit 0
}

// writeNATSConfig renders the NATS config template and writes it to cfgPath.
func (l *Leaf) writeNATSConfig(cfgPath string) error {
	hub, err := hubURL(l.cfg.HubAddress)
	if err != nil {
		return err
	}
	if err := checkConfigValues(l.cfg); err != nil {
		return err
	}
	if !leafPassword.MatchString(os.Getenv(LeafPasswordEnv)) {
		return ErrLeafPassword
	}
	f, err := os.OpenFile(cfgPath+".tmp", os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return fmt.Errorf("hpc leaf: open nats config tmp: %w", err)
	}

	data := struct {
		NodeID     string
		HubAddress string
		TLSDir     string
	}{
		NodeID:     l.cfg.NodeID,
		HubAddress: hub,
		TLSDir:     l.cfg.TLSDir,
	}

	if err := parsedNATSTemplate.Execute(f, data); err != nil {
		_ = f.Close()
		_ = os.Remove(cfgPath + ".tmp")
		return fmt.Errorf("hpc leaf: render nats config: %w", err)
	}

	if err := f.Sync(); err != nil {
		_ = f.Close()
		_ = os.Remove(cfgPath + ".tmp")
		return fmt.Errorf("hpc leaf: fsync nats config: %w", err)
	}

	if err := f.Close(); err != nil {
		return fmt.Errorf("hpc leaf: close nats config tmp: %w", err)
	}

	// Atomic rename — the only commit primitive used here.
	if err := os.Rename(cfgPath+".tmp", cfgPath); err != nil {
		return fmt.Errorf("hpc leaf: rename nats config: %w", err)
	}
	return nil
}
