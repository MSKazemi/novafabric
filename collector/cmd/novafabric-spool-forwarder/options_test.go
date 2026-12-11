package main

import (
	"bytes"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/MSKazemi/novafabric/collector/internal/forwarder"
)

// A zero or negative --interval / --max-events is refused right after parsing,
// as a usage error, with the reason and the usage text.
func TestCheckOptionsRefusesNonPositiveValues(t *testing.T) {
	cases := []struct {
		args   []string
		reason string
	}{
		{[]string{"--spool", "/tmp/s", "--interval", "0s"}, "drain interval must be positive"},
		{[]string{"--spool", "/tmp/s", "--interval", "-1s"}, "drain interval must be positive"},
		{[]string{"--spool", "/tmp/s", "--max-events", "0"}, "max events per pass must be positive"},
		{[]string{"--spool", "/tmp/s", "--max-events", "-5"}, "max events per pass must be positive"},
	}
	for _, c := range cases {
		fs, o, _ := newTestFlags()
		if err := fs.Parse(c.args); err != nil {
			t.Fatalf("%v: parse: %v", c.args, err)
		}
		var out bytes.Buffer
		err := checkOptions(o, &out)
		if !errors.Is(err, forwarder.ErrInvalidOptions) {
			t.Fatalf("%v: err = %v, want ErrInvalidOptions", c.args, err)
		}
		text := out.String()
		if !strings.Contains(text, "error: ") || !strings.Contains(text, c.reason) {
			t.Fatalf("%v: output lacks the reason %q:\n%s", c.args, c.reason, text)
		}
		if !strings.Contains(text, "Usage:") || !strings.Contains(text, "Exit codes:") {
			t.Fatalf("%v: output lacks the usage text:\n%s", c.args, text)
		}
		if strings.Contains(text, "restart") && strings.Contains(text, "re-read the in-flight") {
			t.Fatalf("%v: a usage error must not suggest a restart helps:\n%s", c.args, text)
		}
	}
}

// The defaults and the smallest positive values pass, writing nothing.
func TestCheckOptionsAcceptsPositiveValues(t *testing.T) {
	for _, args := range [][]string{
		{"--spool", "/tmp/s"},
		{"--spool", "/tmp/s", "--interval", "1ns", "--max-events", "1"},
	} {
		fs, o, _ := newTestFlags()
		if err := fs.Parse(args); err != nil {
			t.Fatalf("%v: parse: %v", args, err)
		}
		var out bytes.Buffer
		if err := checkOptions(o, &out); err != nil {
			t.Fatalf("%v: err = %v", args, err)
		}
		if out.Len() != 0 {
			t.Fatalf("%v: unexpected output %q", args, out.String())
		}
	}
}

func TestExitCodeForRunError(t *testing.T) {
	invalid := fmt.Errorf("%w: max events per pass must be positive, got 0", forwarder.ErrInvalidOptions)
	if got := exitCodeForRunError(invalid); got != exitUsage {
		t.Fatalf("invalid options: exit %d, want %d", got, exitUsage)
	}
	if got := exitCodeForRunError(errors.New("forwarder: publish: boom")); got != exitFailure {
		t.Fatalf("drain failure: exit %d, want %d", got, exitFailure)
	}
}

func TestUsageFooterListsTheOptionUsageErrors(t *testing.T) {
	if !strings.Contains(usageFooter, "zero or negative --interval or --max-events") {
		t.Fatalf("usage footer does not list the option usage errors:\n%s", usageFooter)
	}
}
