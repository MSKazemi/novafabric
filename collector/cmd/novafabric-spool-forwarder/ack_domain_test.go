package main

import (
	"bytes"
	"log/slog"
	"os"
	"strings"
	"testing"
)

func TestAckDomain(t *testing.T) {
	for _, c := range []struct {
		name   string
		args   []string
		env    map[string]string
		domain string
		create bool
	}{
		{name: "default", domain: "nova-hub"},
		{name: "standalone", args: []string{"--create-stream"}, domain: "", create: true},
		{name: "standalone from env", env: map[string]string{"NOVAFABRIC_SPOOL_CREATE_STREAM": "1"}, create: true},
		{name: "standalone, domain named", args: []string{"--create-stream", "--hub-domain", "d"}, domain: "d", create: true},
		{name: "standalone, domain in env", args: []string{"--create-stream"},
			env: map[string]string{"NOVAFABRIC_SPOOL_HUB_DOMAIN": "e"}, domain: "e", create: true},
		{name: "check off", args: []string{"--hub-domain="}, domain: ""},
		{name: "check off in env", env: map[string]string{"NOVAFABRIC_SPOOL_HUB_DOMAIN": ""}, domain: ""},
		{name: "flag over env", args: []string{"--hub-domain", "f"},
			env: map[string]string{"NOVAFABRIC_SPOOL_HUB_DOMAIN": "e"}, domain: "f"},
	} {
		t.Run(c.name, func(t *testing.T) {
			// t.Setenv restores; unset the two so the machine's own values do not decide.
			for _, key := range []string{"NOVAFABRIC_SPOOL_CREATE_STREAM", "NOVAFABRIC_SPOOL_HUB_DOMAIN"} {
				unsetenv(t, key)
			}
			for k, v := range c.env {
				t.Setenv(k, v)
			}
			fs, o := newFlagSet()
			if err := fs.Parse(c.args); err != nil {
				t.Fatal(err)
			}
			if got := ackDomain(o, fs); got != c.domain || o.createStream != c.create {
				t.Fatalf("domain %q create %v, want %q %v", got, o.createStream, c.domain, c.create)
			}
		})
	}
}

func unsetenv(t *testing.T, key string) {
	t.Helper()
	t.Setenv(key, "") // registers the restore
	if err := os.Unsetenv(key); err != nil {
		t.Fatal(err)
	}
}

// NOVA_NATS_URL may carry a password. Neither the help text, which a usage
// error also prints, nor the log may repeat it.
func TestNoOutputRepeatsTheURLPassword(t *testing.T) {
	const secret = "s3cr3t-pa55"
	t.Setenv("NOVA_NATS_URL", "nats://nova:"+secret+"@127.0.0.1:1")

	fs, _ := newFlagSet()
	var help bytes.Buffer
	fs.SetOutput(&help)
	fs.Usage()

	var logged bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logged, nil)))
	t.Cleanup(func() { slog.SetDefault(previous) })
	if code := run([]string{"--spool", t.TempDir()}, &bytes.Buffer{}); code != 1 {
		t.Fatalf("exit %d, want 1 (unreachable)", code)
	}

	for name, text := range map[string]string{"help": help.String(), "log": logged.String()} {
		if !strings.Contains(text, "127.0.0.1:1") {
			t.Fatalf("%s does not name the server, so the check is vacuous:\n%s", name, text)
		}
		if strings.Contains(text, secret) {
			t.Fatalf("%s repeats the password:\n%s", name, text)
		}
	}
}
