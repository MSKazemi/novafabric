package main

import (
	"bytes"
	"flag"
	"strings"
	"testing"
	"time"
)

// The stream the forwarder creates is the one the Python consumers bind to by
// default (src/novafabric/evidence_fabric/_nats_names.py). A rename here
// strands every consumer that relies on its default.
func TestDefaultEvidenceStreamIsCanonical(t *testing.T) {
	if defaultEvidenceStream != "NOVA_EVIDENCE" {
		t.Fatalf("defaultEvidenceStream = %q, want NOVA_EVIDENCE", defaultEvidenceStream)
	}
	if defaultEvidenceSubjectPrefix != "nova.evidence" {
		t.Fatalf("defaultEvidenceSubjectPrefix = %q, want nova.evidence", defaultEvidenceSubjectPrefix)
	}
}

// newTestFlags returns a flag set with the forwarder's flags, writing its own
// error output to a buffer.
func newTestFlags() (*flag.FlagSet, *options, *bytes.Buffer) {
	fs := flag.NewFlagSet("novafabric-spool-forwarder", flag.ContinueOnError)
	var out bytes.Buffer
	fs.SetOutput(&out)
	return fs, defineFlags(fs), &out
}

// Every documented flag parses into its option.
func TestDefineFlagsParsesEveryFlag(t *testing.T) {
	t.Setenv("NOVAFABRIC_SPOOL_DIR", "")
	fs, o, _ := newTestFlags()
	err := fs.Parse([]string{
		"--spool", "/tmp/s", "--nats", "nats://h:4222", "--stream", "S",
		"--subject-prefix", "p", "--interval", "2s", "--max-events", "10",
		"--create-stream", "--hub-domain", "d", "--nats-ca", "/tmp/ca.pem",
		"--drain-until-empty", "--max-passes", "7", "--drain-timeout", "3s",
	})
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	want := options{
		spoolDir: "/tmp/s", natsURL: "nats://h:4222", stream: "S", prefix: "p",
		interval: 2 * time.Second, maxEvents: 10,
		drainUntilEmpty: true, maxPasses: 7, drainTimeout: 3 * time.Second,
		createStream: true, hubDomain: "d", natsCA: "/tmp/ca.pem",
	}
	if *o != want {
		t.Fatalf("options = %+v, want %+v", *o, want)
	}
}

// --max-bytes was removed: it bounded nothing in a process that only reads the
// spool. Giving it is now a usage error rather than a silently ignored value.
func TestMaxBytesFlagIsRemoved(t *testing.T) {
	fs, _, out := newTestFlags()
	if fs.Lookup("max-bytes") != nil {
		t.Fatal("--max-bytes is still defined")
	}
	err := fs.Parse([]string{"--spool", "/tmp/s", "--max-bytes", "4096"})
	if err == nil {
		t.Fatal("--max-bytes parsed without error; want an unknown-flag error")
	}
	if !strings.Contains(out.String(), "max-bytes") {
		t.Fatalf("error output does not name the flag: %q", out.String())
	}
}

// The help main prints (usage text, every flag, footer) no longer mentions the
// removed flag, and still lists the flags that remain.
func TestHelpDoesNotMentionMaxBytes(t *testing.T) {
	fs, _ := newFlagSet()
	var help bytes.Buffer
	fs.SetOutput(&help)
	fs.Usage()
	text := help.String()
	if strings.Contains(text, "max-bytes") {
		t.Fatalf("help still mentions --max-bytes:\n%s", text)
	}
	for _, want := range []string{"Usage:", "-spool", "-max-events", "Exit codes:"} {
		if !strings.Contains(text, want) {
			t.Fatalf("help lacks %q:\n%s", want, text)
		}
	}
}

// The spool is opened with a positive bound: spool.Write treats a total at or
// above it as backpressure, so zero would mean "always full" if this process
// ever wrote.
func TestSpoolSizeBoundIsPositive(t *testing.T) {
	if spoolSizeBound <= 0 {
		t.Fatalf("spoolSizeBound = %d, want > 0", spoolSizeBound)
	}
}
