package main

import (
	"bytes"
	"flag"
	"log/slog"
	"strings"
	"testing"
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

// --max-bytes is accepted but bounds nothing in the forwarder, so main logs a
// warning when it is given. The check must see the flag whether its value
// differs from the default or not, and must stay quiet when it is absent.
func TestFlagGivenDetectsMaxBytesOnTheCommandLine(t *testing.T) {
	cases := []struct {
		name string
		args []string
		want bool
	}{
		{"absent", []string{"--spool", "/tmp/s"}, false},
		{"non-default value", []string{"--max-bytes", "4096"}, true},
		{"default value given explicitly", []string{"-max-bytes=1073741824"}, true},
		{"other flag only", []string{"--max-events", "10"}, false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			fs := flag.NewFlagSet("forwarder", flag.ContinueOnError)
			fs.String("spool", "", "")
			fs.Int("max-events", 1000, "")
			fs.Int64("max-bytes", 1<<30, "")
			if err := fs.Parse(tc.args); err != nil {
				t.Fatalf("parse %v: %v", tc.args, err)
			}
			if got := flagGiven(fs, "max-bytes"); got != tc.want {
				t.Fatalf("flagGiven(%v) = %v, want %v", tc.args, got, tc.want)
			}
		})
	}
}

// Failure case: an unknown flag name is never reported as given.
func TestFlagGivenUnknownName(t *testing.T) {
	fs := flag.NewFlagSet("forwarder", flag.ContinueOnError)
	fs.Int64("max-bytes", 1<<30, "")
	if err := fs.Parse([]string{"--max-bytes", "1"}); err != nil {
		t.Fatal(err)
	}
	if flagGiven(fs, "no-such-flag") {
		t.Fatal("flagGiven reported an undefined flag as given")
	}
}

// newForwarderFlags mirrors the flags main defines that matter for the
// ignored-flag warning.
func newForwarderFlags() *flag.FlagSet {
	fs := flag.NewFlagSet("forwarder", flag.ContinueOnError)
	fs.String("spool", "", "")
	fs.Int("max-events", 1000, "")
	fs.Int64("max-bytes", 1<<30, "")
	return fs
}

// warnOutput parses args, runs warnIgnoredFlags against a text logger and
// returns what it logged.
func warnOutput(t *testing.T, args []string) string {
	t.Helper()
	fs := newForwarderFlags()
	if err := fs.Parse(args); err != nil {
		t.Fatalf("parse %v: %v", args, err)
	}
	maxBytes := fs.Lookup("max-bytes").Value.(flag.Getter).Get().(int64)
	var buf bytes.Buffer
	warnIgnoredFlags(fs, slog.New(slog.NewTextHandler(&buf, nil)), maxBytes)
	return buf.String()
}

// Given --max-bytes, the forwarder logs one WARN line that says the flag has
// no effect and carries the value it was given.
func TestMaxBytesWarningIsLoggedWhenTheFlagIsGiven(t *testing.T) {
	cases := []struct {
		args []string
		want string
	}{
		{[]string{"--spool", "/tmp/s", "--max-bytes", "4096"}, "max_bytes=4096"},
		{[]string{"-max-bytes=1073741824"}, "max_bytes=1073741824"}, // the default, given explicitly
	}
	for _, tc := range cases {
		out := warnOutput(t, tc.args)
		if strings.Count(out, "\n") != 1 {
			t.Fatalf("args %v: want exactly one log line, got %q", tc.args, out)
		}
		for _, part := range []string{"level=WARN", "--max-bytes has no effect", tc.want} {
			if !strings.Contains(out, part) {
				t.Fatalf("args %v: log line lacks %q: %q", tc.args, part, out)
			}
		}
	}
}

// Without --max-bytes nothing is logged, even when other flags are given.
func TestMaxBytesWarningIsNotLoggedWithoutTheFlag(t *testing.T) {
	for _, args := range [][]string{
		nil,
		{"--spool", "/tmp/s"},
		{"--max-events", "10"},
	} {
		if out := warnOutput(t, args); out != "" {
			t.Fatalf("args %v: want no log output, got %q", args, out)
		}
	}
}
