package main

import (
	"bytes"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// Any user of a compute node can listen on the leaf node's port while the leaf
// is down. The forwarder therefore dials only TLS, where the server has to prove
// who it is before it is sent the password or an event.
func TestCheckServer(t *testing.T) {
	for url, ok := range map[string]bool{
		"tls://127.0.0.1:4222":                         true,
		"tls://nova-forwarder:s3cretpw@127.0.0.1:4222": true,
		"tls://a:4222,tls://b:4222":                    true,
		"nats://127.0.0.1:4222":                        false,
		"127.0.0.1:4222":                               false,
		"tls://a:4222,nats://b:4222":                   false,
		"tls://a:4222,b:4222":                          false,
		"ws://127.0.0.1:4222":                          false,
		"":                                             false,
		"tls://s3cretpw/x@127.0.0.1:4222":              false,
		"tls://nova:s3cretpw#x@127.0.0.1:4222":         false,
		"tls://nova:s3cretpw%2Fx@127.0.0.1:4222":       true,
	} {
		t.Setenv("NOVA_NATS_URL", url)
		fs, opts := newFlagSet()
		require.NoError(t, fs.Parse(nil))
		if url == "" {
			opts.natsURL = ""
		}
		err := checkServer(opts, fs)
		assert.Equal(t, ok, err == nil, "%q: %v", url, err)
		if err != nil {
			assert.NotContains(t, err.Error(), "s3cretpw")
		}
	}
}

func TestTheDefaultServerIsTLS(t *testing.T) {
	t.Setenv("NOVA_NATS_URL", "")
	_, opts := newFlagSet()
	assert.Equal(t, "tls://127.0.0.1:4222", opts.natsURL)
}

// A command line is readable by every user of the node; the environment is not.
func TestAPasswordOnTheCommandLineIsRefused(t *testing.T) {
	const secret = "s3cretpw"
	t.Setenv("NOVA_NATS_URL", "")
	for _, url := range []string{
		"tls://nova:" + secret + "@127.0.0.1:1",
		"tls://" + secret + "@127.0.0.1:1", // a token
	} {
		var out bytes.Buffer
		code := run([]string{"--spool", t.TempDir(), "--nats", url}, &out)
		assert.Equal(t, exitUsage, code, url)
		assert.NotContains(t, out.String(), secret)
	}
}

func TestAPlaintextServerIsAUsageError(t *testing.T) {
	t.Setenv("NOVA_NATS_URL", "nats://127.0.0.1:1")
	var out bytes.Buffer
	assert.Equal(t, exitUsage, run([]string{"--spool", t.TempDir()}, &out))
}

func TestNATSCAComesFromTheFlagOrTheEnvironment(t *testing.T) {
	t.Setenv("NOVAFABRIC_SPOOL_NATS_CA", "/etc/nats/tls/local.crt")
	_, opts := newFlagSet()
	assert.Equal(t, "/etc/nats/tls/local.crt", opts.natsCA)
}
