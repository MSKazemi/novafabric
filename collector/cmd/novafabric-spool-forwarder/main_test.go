package main

import (
	"flag"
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

func TestMaxBytesWarningSaysItHasNoEffect(t *testing.T) {
	if !strings.Contains(maxBytesIgnoredMessage, "--max-bytes has no effect") {
		t.Fatalf("warning text %q does not say the flag has no effect", maxBytesIgnoredMessage)
	}
}
