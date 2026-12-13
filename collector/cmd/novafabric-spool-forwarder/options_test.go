package main

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"path/filepath"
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
		fs.SetOutput(&out)
		err := checkOptions(o, fs)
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
		if !strings.Contains(text, "Max events read and published per drain pass") {
			t.Fatalf("%v: output lacks the flag list:\n%s", c.args, text)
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
		fs.SetOutput(&out)
		if err := checkOptions(o, fs); err != nil {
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

// The refusal comes before the spool is opened (which would create the
// directory) or NATS is dialled, and the process exit code is the usage one.
func TestRunRefusesBadOptionsBeforeTouchingTheSpool(t *testing.T) {
	for _, bad := range [][]string{{"--max-events", "0"}, {"--interval", "-1s"}} {
		dir := filepath.Join(t.TempDir(), "absent")
		args := append([]string{"--spool", dir, "--nats", "nats://127.0.0.1:1"}, bad...)
		var out bytes.Buffer
		if got := run(args, &out); got != 2 {
			t.Fatalf("%v: exit %d, want 2\n%s", bad, got, out.String())
		}
		if _, err := os.Stat(dir); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("%v: the spool directory was created (stat err %v)", bad, err)
		}
		if !strings.Contains(out.String(), "error: ") {
			t.Fatalf("%v: no error line:\n%s", bad, out.String())
		}
	}
}
